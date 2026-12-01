import 'dart:convert';
import 'dart:io';

import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:timezone/timezone.dart' as tz;

import 'models.dart';

/// 마감 임박 알림: 저장한 공고의 접수 마감 N일 전 오전 9시(한국 시간)쯤 폰이 스스로 띄운다.
/// 서버는 관여하지 않고, 저장한 공고와 설정은 폰 밖으로 나가지 않는다.
const reminderHourKst = 9;

/// 지난 알림 기록을 들고 있는 기간. 늦게 도착 중인 알림을 지우지 않으려고 바로 버리지 않는다.
const _keepPast = Duration(days: 3);

/// 마감일 [end] 의 [daysBefore]일 전 한국 시간 오전 9시(UTC 로 표현).
DateTime reminderTime(DateTime end, int daysBefore) =>
    DateTime.utc(end.year, end.month, end.day - daysBefore, reminderHourKst - 9);

/// 공고·마감일·며칠 전이 같으면 항상 같은 번호. 마감일이 바뀌면 번호도 바뀌어 옛 예약이 취소된다.
int reminderId(String noticeId, String end, int daysBefore) {
  var h = 0x811c9dc5;
  for (final b in utf8.encode('$noticeId|$end|$daysBefore')) {
    h = ((h ^ b) * 0x01000193) & 0xffffffff;
  }
  return h & 0x7fffffff;
}

class Reminder {
  const Reminder({
    required this.id,
    required this.noticeId,
    required this.daysBefore,
    required this.at,
    required this.title,
    required this.body,
    required this.url,
  });

  factory Reminder.forNotice(Notice n, DateTime end, int daysBefore) {
    final day = '${end.year}-${end.month}-${end.day}';
    return Reminder(
      id: reminderId(n.id, day, daysBefore),
      noticeId: n.id,
      daysBefore: daysBefore,
      at: reminderTime(end, daysBefore),
      // 알림이 늦게 떠도 틀리지 않게 마감 날짜를 함께 적는다.
      title: daysBefore == 0
          ? '접수 마감 당일 · ${end.month}.${end.day}'
          : '접수 마감 D-$daysBefore · ${end.month}.${end.day}까지',
      body: n.title,
      url: n.url,
    );
  }

  factory Reminder.fromJson(Map<String, dynamic> j) => Reminder(
        id: j['id'] as int,
        noticeId: j['notice'] as String,
        daysBefore: j['days'] as int,
        at: DateTime.parse(j['at'] as String),
        title: j['title'] as String,
        body: j['body'] as String,
        url: j['url'] as String,
      );

  final int id;
  final String noticeId;
  final int daysBefore;
  final DateTime at; // UTC
  final String title;
  final String body;
  final String url;

  Map<String, dynamic> toJson() => {
        'id': id,
        'notice': noticeId,
        'days': daysBefore,
        'at': at.toIso8601String(),
        'title': title,
        'body': body,
        'url': url,
      };
}

class ReminderPlan {
  const ReminderPlan(this.cancel, this.schedule, this.records);
  final List<int> cancel; // 지울 알림 번호
  final List<Reminder> schedule; // (다시) 예약할 알림
  final List<Reminder> records; // 다음 비교를 위해 남길 기록
}

/// 지금 저장한 공고·설정에 맞게 무엇을 예약하고 무엇을 지울지 정한다.
ReminderPlan planReminders({
  required List<Reminder> recorded,
  required Set<String> favorites,
  required List<int> days,
  required List<Notice> notices,
  required DateTime now,
}) {
  final found = {
    for (final n in notices)
      if (favorites.contains(n.id)) n.id: n,
  };
  final wanted = <int, Reminder>{};
  for (final n in found.values) {
    final end = n.applyEnd;
    if (end == null || n.isResult) continue;
    for (final d in days) {
      final r = Reminder.forNotice(n, end, d);
      wanted[r.id] = r;
    }
  }
  // 수집 실패 등으로 목록에서 잠깐 빠진 저장 공고는 잡아 둔 알림을 유지한다.
  for (final r in recorded) {
    if (favorites.contains(r.noticeId) &&
        !found.containsKey(r.noticeId) &&
        days.contains(r.daysBefore)) {
      wanted[r.id] = r;
    }
  }
  final schedule = [
    for (final r in wanted.values)
      if (r.at.isAfter(now)) r,
  ]..sort((a, b) => a.at.compareTo(b.at));
  return ReminderPlan(
    [
      for (final r in recorded)
        if (!wanted.containsKey(r.id)) r.id,
    ],
    schedule,
    [
      ...schedule,
      // 시각이 지났어도 여전히 유효한 것은 건드리지 않는다(늦게 오는 중이거나 알림창에 있음).
      for (final r in recorded)
        if (!r.at.isAfter(now) &&
            wanted.containsKey(r.id) &&
            now.difference(r.at) < _keepPast)
          r,
    ],
  );
}

/// 공고를 저장했을 때 마감 알림이 어떻게 되는지 알려 주는 문구. 알림을 모두 껐으면 null.
String? savedMessage(Notice n, List<int> days, bool allowed, DateTime now) {
  if (days.isEmpty || n.isResult) return null;
  final end = n.applyEnd;
  if (end == null) return '저장했어요. 마감일 정보가 없어 마감 알림은 없어요';
  final left = [
    for (final d in days)
      if (reminderTime(end, d).isAfter(now.toUtc())) d,
  ]..sort((a, b) => b.compareTo(a));
  if (left.isEmpty) return '저장했어요. 알림 시각이 지나 마감 알림은 없어요';
  if (!allowed) return '저장했어요. 마감 알림을 받으려면 알림을 켜 주세요';
  final when = left.map((d) => d == 0 ? '당일' : '$d일 전').join('·');
  return '저장했어요. 마감 $when 오전 9시쯤 알려드려요';
}

/// 폰에 알림을 예약하는 부분. 테스트에서는 [NoopReminderService] 를 쓴다.
abstract class ReminderService {
  Future<void> init(void Function(String id, String url) onOpen);
  Future<void> sync(Set<String> favorites, List<int> days, List<Notice> notices);

  /// 기기에서 이 앱의 알림이 켜져 있는지.
  Future<bool> allowed();

  /// 알림 권한을 요청하고, 그래도 꺼져 있으면(창이 더 안 뜨는 경우) 앱 알림 설정 화면을 연다.
  Future<void> turnOn();
}

class NoopReminderService implements ReminderService {
  @override
  Future<void> init(void Function(String id, String url) onOpen) async {}
  @override
  Future<void> sync(Set<String> favorites, List<int> days, List<Notice> notices) async {}
  @override
  Future<bool> allowed() async => true;
  @override
  Future<void> turnOn() async {}
}

class LocalReminderService implements ReminderService {
  LocalReminderService(this._prefs);
  final SharedPreferences _prefs;
  final _plugin = FlutterLocalNotificationsPlugin();
  static const _key = 'deadline_reminders';
  static const _channel = 'housing_alert_deadline';
  bool _ready = false;
  Future<void>? _initing;
  Future<void> _queue = Future.value();

  AndroidFlutterLocalNotificationsPlugin? get _android =>
      _plugin.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>();

  @override
  Future<void> init(void Function(String id, String url) onOpen) => _initing = _init(onOpen);

  Future<void> _init(void Function(String id, String url) onOpen) async {
    if (!Platform.isAndroid) return;
    void open(String? payload) {
      try {
        final j = jsonDecode(payload ?? '') as Map<String, dynamic>;
        onOpen('${j['id']}', '${j['url']}');
      } catch (_) {}
    }

    try {
      await _plugin.initialize(
        settings: const InitializationSettings(
            android: AndroidInitializationSettings('ic_stat_deadline')),
        onDidReceiveNotificationResponse: (r) => open(r.payload),
      );
      _ready = true;
      final launch = await _plugin.getNotificationAppLaunchDetails();
      if (launch?.didNotificationLaunchApp ?? false) {
        open(launch!.notificationResponse?.payload);
      }
    } catch (_) {}
  }

  /// 동시에 여러 번 불려도 차례대로 처리한다.
  @override
  Future<void> sync(Set<String> favorites, List<int> days, List<Notice> notices) =>
      _queue = _queue.then((_) => _apply(favorites, days, notices)).catchError((_) {});

  List<Reminder> _load() {
    try {
      return [
        for (final j in jsonDecode(_prefs.getString(_key) ?? '[]') as List)
          Reminder.fromJson(j as Map<String, dynamic>),
      ];
    } catch (_) {
      return [];
    }
  }

  Future<void> _apply(Set<String> favorites, List<int> days, List<Notice> notices) async {
    await _initing;
    if (!_ready) return;
    final recorded = _load();
    final plan = planReminders(
      recorded: recorded,
      favorites: favorites,
      days: days,
      notices: notices,
      now: DateTime.now().toUtc(),
    );
    // 중간에 앱이 꺼져도 다음에 지울 수 있게, 지울 것과 새것을 모두 먼저 기록한다.
    await _save([
      ...plan.records,
      for (final r in recorded)
        if (plan.cancel.contains(r.id)) r,
    ]);
    for (final id in plan.cancel) {
      await _plugin.cancel(id: id);
    }
    for (final r in plan.schedule) {
      try {
        await _plugin.zonedSchedule(
          id: r.id,
          title: r.title,
          body: r.body,
          scheduledDate: tz.TZDateTime.from(r.at, tz.UTC),
          notificationDetails: NotificationDetails(
            android: AndroidNotificationDetails(
              _channel,
              '마감 임박 알림',
              channelDescription: '저장한 공고의 접수 마감 전 알림',
              importance: Importance.high,
              priority: Priority.high,
              styleInformation: BigTextStyleInformation(r.body),
            ),
          ),
          // 정확한 알람 권한은 쓰지 않는다. 절전 상태에서는 조금 늦을 수 있다.
          androidScheduleMode: AndroidScheduleMode.inexactAllowWhileIdle,
          payload: jsonEncode({'id': r.noticeId, 'url': r.url}),
        );
      } catch (_) {} // 하나가 실패해도 나머지는 예약한다(다음 동기화에서 다시 시도).
    }
    await _save(plan.records);
  }

  Future<void> _save(List<Reminder> list) =>
      _prefs.setString(_key, jsonEncode([for (final r in list) r.toJson()]));

  @override
  Future<bool> allowed() async {
    try {
      return await _android?.areNotificationsEnabled() ?? true;
    } catch (_) {
      return true;
    }
  }

  @override
  Future<void> turnOn() async {
    try {
      await _android?.requestNotificationsPermission();
      if (!await allowed()) await _android?.openAppNotificationSettings();
    } catch (_) {}
  }
}

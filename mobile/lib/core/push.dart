import 'dart:io';

import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'config.dart';
import 'models.dart';

/// 푸시 알림(FCM 주제 구독). 서버·기기 등록 없이, 관심 지역·유형에 해당하는 주제만 구독한다.
/// 주제 이름 규칙은 server/app/topic_push.py 와 같다: n_<시·도 번호>_<유형 번호>, 못 찾으면 x.
abstract class PushService {
  Future<void> init();
  Future<void> sync(Subscription s);
}

class NoopPushService implements PushService {
  @override
  Future<void> init() async {}
  @override
  Future<void> sync(Subscription s) async {}
}

/// 구독 조건 → 주제 집합. 빈 목록은 "전체"(알 수 없는 값 x 포함).
Set<String> topicsFor(Subscription s) {
  final sidos = s.sido.isEmpty
      ? [for (var i = 0; i < sidoList.length; i++) '$i', 'x']
      : [
          for (final v in s.sido)
            if (sidoList.contains(v)) '${sidoList.indexOf(v)}',
        ];
  final cats = s.categories.isEmpty
      ? [for (var i = 0; i < categoryList.length; i++) '$i', 'x']
      : [
          for (final v in s.categories)
            if (categoryList.contains(v)) '${categoryList.indexOf(v)}',
        ];
  return {
    for (final a in sidos)
      for (final b in cats) 'n_${a}_$b',
  };
}

/// 앱이 구독할 수 있는 모든 주제.
Set<String> allTopics() => topicsFor(const Subscription());

/// 저장해 둔 구독 목록을 [want] 에 맞춘다.
/// 도중에 앱이 꺼지거나 실패하면 '미완료' 표시가 남아, 다음에 원하는 주제를 전부 다시 구독한다.
/// 처음 한 번은 원하지 않는 모든 주제를 해제해, 예전 버전이 남긴 구독을 지운다.
Future<void> applyTopics(
  SharedPreferences prefs,
  Set<String> want, {
  required Future<void> Function(String) subscribe,
  required Future<void> Function(String) unsubscribe,
}) async {
  const key = 'fcm_topics', dirtyKey = 'fcm_dirty', cleanKey = 'fcm_clean_v1';
  final have = (prefs.getStringList(key) ?? const <String>[]).toSet();
  final clean = prefs.getBool(cleanKey) ?? false;
  final redo = !clean || (prefs.getBool(dirtyKey) ?? false);
  final drop = (clean ? have : {...have, ...allTopics()}).difference(want);
  final add = redo ? want : want.difference(have);
  if (drop.isEmpty && add.isEmpty) return;
  // 시작하기 전에 적어 둔다: 중간에 끊겨도 해제해야 할 주제를 잊지 않는다.
  await prefs.setStringList(key, {...have, ...want}.toList());
  await prefs.setBool(dirtyKey, true);
  for (final t in drop) {
    await unsubscribe(t);
  }
  for (final t in add) {
    await subscribe(t);
  }
  await prefs.setStringList(key, want.toList());
  await prefs.setBool(dirtyKey, false);
  await prefs.setBool(cleanKey, true);
}

class FcmPushService implements PushService {
  FcmPushService(this._prefs, {this.onOpen});
  final SharedPreferences _prefs;

  /// 알림을 눌러 앱이 열렸을 때(id, url). 앱이 꺼져 있다가 열린 경우도 포함한다.
  final void Function(String id, String url)? onOpen;
  bool _ready = false;
  static const _askedKey = 'push_asked';

  /// 알림 권한을 아직 안 물어봤고 기기도 허용 여부를 정하지 않았으면 true (Android 13+ 첫 실행).
  Future<bool> needsAsk() async {
    if (!_ready || (_prefs.getBool(_askedKey) ?? false)) return false;
    try {
      final st = await FirebaseMessaging.instance.getNotificationSettings();
      return st.authorizationStatus == AuthorizationStatus.notDetermined;
    } catch (_) {
      return false;
    }
  }

  /// 설명 화면에서 사용자가 '받기'를 눌렀을 때 시스템 권한창을 띄운다. 한 번만 묻는다.
  Future<void> requestPermission() async {
    await _prefs.setBool(_askedKey, true);
    try {
      await FirebaseMessaging.instance.requestPermission();
    } catch (_) {}
    final s = _last;
    if (s != null) await sync(s); // 허용했다면 이제 구독
  }

  Future<void> markAsked() => _prefs.setBool(_askedKey, true);

  @override
  Future<void> init() async {
    if (!Platform.isAndroid) return; // iOS 는 Firebase iOS 앱을 등록한 뒤에 켠다
    try {
      await Firebase.initializeApp();
      _ready = true;
      FirebaseMessaging.onMessageOpenedApp.listen(_opened);
      final first = await FirebaseMessaging.instance.getInitialMessage();
      if (first != null) _opened(first);
    } catch (_) {}
  }

  void _opened(RemoteMessage m) =>
      onOpen?.call('${m.data['id'] ?? ''}', '${m.data['url'] ?? ''}');

  Subscription? _last;

  /// 알림이 허용된 상태인지. 확인 실패 시 true (구독 시도는 무해하다).
  Future<bool> _allowed() async {
    try {
      final st = await FirebaseMessaging.instance.getNotificationSettings();
      return st.authorizationStatus == AuthorizationStatus.authorized ||
          st.authorizationStatus == AuthorizationStatus.provisional;
    } catch (_) {
      return true;
    }
  }

  Future<void> _queue = Future.value();

  /// 설정을 연달아 바꿔도 구독 작업이 겹치지 않게 한 줄로 세우고, 항상 마지막 설정을 따른다.
  @override
  Future<void> sync(Subscription s) {
    if (!_ready) return Future.value();
    _last = s;
    return _queue = _queue.then((_) => _apply());
  }

  Future<void> _apply() async {
    try {
      // 알림을 거부했거나 아직 안 정했으면 구독하지 않고, 이미 구독한 주제는 해제한다.
      final want = await _allowed() ? topicsFor(_last!) : <String>{};
      final m = FirebaseMessaging.instance;
      await applyTopics(_prefs, want,
          subscribe: m.subscribeToTopic, unsubscribe: m.unsubscribeFromTopic);
    } catch (_) {}
  }
}

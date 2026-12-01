import 'package:flutter_test/flutter_test.dart';
import 'package:housing_alert/core/models.dart';
import 'package:housing_alert/core/reminders.dart';

Notice _n(String id, {String? end = '2026-12-10', List<String> tags = const ['분양']}) =>
    Notice.fromJson({
      'id': id,
      'source': 'LH',
      'title': '공고 $id',
      'tags': tags,
      'sido': '서울',
      'url': 'https://example.com/$id',
      'apply_end': end,
    });

ReminderPlan _plan(List<Notice> notices,
        {List<Reminder> recorded = const [],
        Set<String> fav = const {'a'},
        List<int> days = const [3, 1],
        DateTime? now}) =>
    planReminders(
        recorded: recorded,
        favorites: fav,
        days: days,
        notices: notices,
        now: now ?? DateTime.utc(2026, 12, 1));

void main() {
  test('한국 시간 오전 9시, 달이 바뀌어도 맞다', () {
    expect(reminderTime(DateTime(2026, 12, 10), 3), DateTime.utc(2026, 12, 7));
    expect(reminderTime(DateTime(2027, 1, 1), 1), DateTime.utc(2026, 12, 31));
  });

  test('저장한 공고 중 마감일 있는 것의 아직 안 지난 시각만 예약', () {
    final p = _plan([_n('a'), _n('b')]);
    expect(p.schedule.map((r) => '${r.noticeId}${r.daysBefore}'), ['a3', 'a1']);
    expect(p.cancel, isEmpty);
    expect(_plan([_n('a', end: null)]).schedule, isEmpty);
    expect(_plan([_n('a', tags: ['분양', '결과'])]).schedule, isEmpty);
    // D-3 시각이 지난 뒤에는 D-1 만 남는다
    expect(_plan([_n('a')], now: DateTime.utc(2026, 12, 7, 1)).schedule.single.daysBefore, 1);
  });

  test('마감일이 바뀌면 옛 예약을 지우고 새로 잡는다', () {
    final old = _plan([_n('a')]).records;
    final p = _plan([_n('a', end: '2026-12-20')], recorded: old);
    expect(p.cancel.toSet(), old.map((r) => r.id).toSet());
    expect(p.schedule.map((r) => r.at.day), [17, 19]);
  });

  test('저장 해제·날짜 선택 해제는 취소', () {
    final old = _plan([_n('a')]).records;
    expect(_plan([_n('a')], recorded: old, fav: {}).cancel.length, 2);
    final p = _plan([_n('a')], recorded: old, days: [1]);
    expect(p.cancel, [old.firstWhere((r) => r.daysBefore == 3).id]);
    expect(p.schedule.single.daysBefore, 1);
  });

  test('목록에서 잠깐 빠진 저장 공고의 예약은 유지', () {
    final old = _plan([_n('a')]).records;
    final p = _plan([], recorded: old);
    expect(p.cancel, isEmpty);
    expect(p.schedule.length, 2);
  });

  test('시각이 지난 알림은 지우지 않고 며칠 뒤 기록만 버린다', () {
    final old = _plan([_n('a')]).records;
    final late = _plan([_n('a')], recorded: old, now: DateTime.utc(2026, 12, 7, 0, 30));
    expect(late.cancel, isEmpty);
    expect(late.records.length, 2);
    final later = _plan([_n('a')], recorded: late.records, now: DateTime.utc(2026, 12, 13));
    expect(later.cancel, isEmpty);
    expect(later.records, isEmpty);
  });

  test('기록 저장·복원, 같은 입력은 같은 번호', () {
    final r = _plan([_n('a')]).records.first;
    final back = Reminder.fromJson(r.toJson());
    expect([back.id, back.at, back.title, back.url], [r.id, r.at, r.title, r.url]);
    expect(_plan([_n('a')]).records.first.id, r.id);
  });

  test('저장 안내 문구', () {
    final now = DateTime.utc(2026, 12, 1);
    expect(savedMessage(_n('a'), [3, 1], true, now), contains('3일 전·1일 전'));
    expect(savedMessage(_n('a'), [3, 1], false, now), contains('알림을 켜'));
    expect(savedMessage(_n('a', end: null), [3], true, now), contains('마감일 정보가 없어'));
    expect(savedMessage(_n('a', end: '2026-11-01'), [3], true, now), contains('지나'));
    expect(savedMessage(_n('a'), [], true, now), isNull);
  });
}

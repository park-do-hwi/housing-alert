import 'package:flutter_test/flutter_test.dart';
import 'package:housing_alert/core/push.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  late Set<String> server; // FCM 에 실제로 구독된 주제

  Future<void> run(SharedPreferences p, Set<String> want, {int? failAfter}) {
    var n = 0;
    void step() {
      if (failAfter != null && n++ >= failAfter) throw StateError('끊김');
    }

    return applyTopics(p, want, subscribe: (t) async {
      step();
      server.add(t);
    }, unsubscribe: (t) async {
      step();
      server.remove(t);
    });
  }

  test('예전 버전이 남긴 강원 구독을 지운다', () async {
    SharedPreferences.setMockInitialValues({
      'fcm_topics': ['n_0_3']
    });
    final p = await SharedPreferences.getInstance();
    server = {'n_0_3', 'n_9_3'};
    await run(p, {'n_0_3', 'n_1_3'});
    expect(server, {'n_0_3', 'n_1_3'});
  });

  test('전체 구독 도중 끊겨도 다음에 맞춰진다', () async {
    SharedPreferences.setMockInitialValues({'fcm_clean_v1': true});
    final p = await SharedPreferences.getInstance();
    server = {};
    await expectLater(run(p, allTopics(), failAfter: 60), throwsStateError);
    await run(p, {'n_0_3'});
    expect(server, {'n_0_3'});
  });
}

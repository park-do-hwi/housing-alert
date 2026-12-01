import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/config.dart';
import '../core/models.dart';
import '../core/providers.dart';

/// 관심 지역·유형·키워드 편집 폼. 온보딩과 설정 화면에서 공용으로 쓴다.
class SubscriptionEditor extends StatefulWidget {
  const SubscriptionEditor({super.key, required this.initial, required this.onChanged});
  final Subscription initial;
  final ValueChanged<Subscription> onChanged;

  @override
  State<SubscriptionEditor> createState() => _SubscriptionEditorState();
}

class _SubscriptionEditorState extends State<SubscriptionEditor> {
  late Subscription s = widget.initial;
  late final kw = TextEditingController(text: s.keywords.join(', '));
  late final ex = TextEditingController(text: s.excludeKeywords.join(', '));

  void _emit(Subscription n) {
    setState(() => s = n);
    widget.onChanged(n);
  }

  static List<String> _split(String v) =>
      v.split(',').map((e) => e.trim()).where((e) => e.isNotEmpty).toList();

  @override
  void dispose() {
    kw.dispose();
    ex.dispose();
    super.dispose();
  }

  Widget _chips(List<String> all, List<String> sel, ValueChanged<List<String>> on) => Wrap(
        spacing: 8,
        runSpacing: 4,
        children: [
          for (final v in all)
            FilterChip(
              label: Text(v),
              selected: sel.contains(v),
              onSelected: (on_) => on(on_ ? [...sel, v] : sel.where((e) => e != v).toList()),
            ),
        ],
      );

  @override
  Widget build(BuildContext context) {
    final h = Theme.of(context).textTheme.titleMedium;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('관심 지역', style: h),
      const Text('선택하지 않으면 전국 공고를 받아요', style: TextStyle(fontSize: 12)),
      const SizedBox(height: 8),
      _chips(sidoList, s.sido, (v) => _emit(s.copyWith(sido: v))),
      const SizedBox(height: 20),
      Text('공고 유형', style: h),
      const Text('선택하지 않으면 모든 유형을 받아요', style: TextStyle(fontSize: 12)),
      const SizedBox(height: 8),
      _chips(categoryList, s.categories, (v) => _emit(s.copyWith(categories: v))),
      const SizedBox(height: 20),
      Text('마감 임박 알림', style: h),
      const Text('저장(북마크)한 공고의 접수 마감 전 오전 9시쯤 알려드려요', style: TextStyle(fontSize: 12)),
      const SizedBox(height: 8),
      Wrap(spacing: 8, runSpacing: 4, children: [
        for (final d in const [3, 2, 1, 0])
          FilterChip(
            label: Text(d == 0 ? '당일' : '$d일 전'),
            selected: s.remindDays.contains(d),
            onSelected: (on) => _emit(s.copyWith(
                remindDays: [...s.remindDays.where((e) => e != d), if (on) d]
                  ..sort((a, b) => b.compareTo(a)))),
          ),
      ]),
      const SizedBox(height: 4),
      const Text(
        '마감일 정보가 있는 공고만 알려드려요(SH·GH 공고는 대부분 없어요). '
        '폰 절전 상태에 따라 늦을 수 있고, 앱을 오래 열지 않으면 바뀐 마감일이 반영되지 않아요.',
        style: TextStyle(fontSize: 12),
      ),
      const _NotificationOff(),
      const SizedBox(height: 28),
      Text('목록 필터 키워드', style: h),
      const Text("공고 목록의 '내 조건'에만 적용되고, 알림에는 적용되지 않아요", style: TextStyle(fontSize: 12)),
      const SizedBox(height: 12),
      Text('포함할 키워드', style: h),
      const SizedBox(height: 8),
      TextField(
        controller: kw,
        decoration: const InputDecoration(hintText: '예: 신혼, 84㎡ (쉼표로 구분)', border: OutlineInputBorder()),
        onChanged: (v) => _emit(s.copyWith(keywords: _split(v))),
      ),
      const SizedBox(height: 16),
      Text('제외할 키워드', style: h),
      const SizedBox(height: 8),
      TextField(
        controller: ex,
        decoration: const InputDecoration(hintText: '예: 오피스텔', border: OutlineInputBorder()),
        onChanged: (v) => _emit(s.copyWith(excludeKeywords: _split(v))),
      ),
    ]);
  }
}

/// 기기 알림이 꺼져 있을 때만 보이는 안내와 켜기 버튼.
class _NotificationOff extends ConsumerWidget {
  const _NotificationOff();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    if (ref.watch(notificationAllowedProvider).value != false) return const SizedBox.shrink();
    final error = Theme.of(context).colorScheme.error;
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('기기 알림이 꺼져 있어 마감 알림이 오지 않아요', style: TextStyle(color: error)),
        const Text('알림을 켜면 새 공고 알림(관심 지역·유형, 정하지 않으면 전체)도 함께 와요',
            style: TextStyle(fontSize: 12)),
        const SizedBox(height: 8),
        OutlinedButton.icon(
          icon: const Icon(Icons.notifications_active_outlined),
          label: const Text('알림 켜기'),
          onPressed: () async {
            final container = ProviderScope.containerOf(context, listen: false);
            await ref.read(reminderServiceProvider).turnOn();
            container.invalidate(notificationAllowedProvider);
          },
        ),
      ]),
    );
  }
}

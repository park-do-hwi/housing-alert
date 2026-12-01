-keep class com.kakao.vectormap.** { *; }
-keep interface com.kakao.vectormap.**

# AdMob 이 끌어오는 WorkManager(Room) 클래스가 R8 에 지워져 앱이 시작하자마자 죽는 문제 방지
-keep class * extends androidx.room.RoomDatabase { <init>(...); }
-keep class androidx.work.impl.WorkDatabase_Impl { *; }
-keep class androidx.work.impl.** { *; }
-keep class androidx.work.** { *; }
-dontwarn androidx.work.**

# 예약 알림은 Gson 으로 저장했다가 다시 읽는다: R8 이 지우거나 이름을 바꾸면 알림이 조용히 안 뜬다
-keepattributes Signature,*Annotation*
-keep class com.dexterous.** { *; }
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken

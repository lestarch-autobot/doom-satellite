// ======================================================================
// \title  KeyWatchdogTestMain.cpp
// \brief  cpp file for KeyWatchdog component test main function
// ======================================================================

#include "KeyWatchdogTester.hpp"

TEST(Forward, PressAndReleasePassThrough) {
    Components::KeyWatchdogTester tester;
    tester.testPressAndReleasePassThrough();
}

TEST(Forward, RepeatsAreAbsorbed) {
    Components::KeyWatchdogTester tester;
    tester.testRepeatsAreAbsorbed();
}

TEST(Forward, UnheldKeyUpIsForwarded) {
    Components::KeyWatchdogTester tester;
    tester.testUnheldKeyUpIsForwarded();
}

TEST(Forward, InvalidCodeIsNotTracked) {
    Components::KeyWatchdogTester tester;
    tester.testInvalidCodeIsNotTracked();
}

TEST(Timeout, ReleasesOnTheLastCycle) {
    Components::KeyWatchdogTester tester;
    tester.testTimeoutReleasesOnTheLastCycle();
}

TEST(Timeout, RepeatsKeepAKeyHeld) {
    Components::KeyWatchdogTester tester;
    tester.testRepeatsKeepAKeyHeld();
}

TEST(Timeout, KeysTimeOutIndependently) {
    Components::KeyWatchdogTester tester;
    tester.testKeysTimeOutIndependently();
}

TEST(Timeout, TimedOutKeyStaysUpUntilReleased) {
    Components::KeyWatchdogTester tester;
    tester.testTimedOutKeyStaysUpUntilReleased();
}

TEST(Timeout, LateRepeatIsNotASecondPress) {
    Components::KeyWatchdogTester tester;
    tester.testLateRepeatIsNotASecondPress();
}

TEST(Threads, SenderAndRateGroupTogether) {
    Components::KeyWatchdogTester tester(true);
    tester.testTwoThreads();
}

TEST(Timeout, EveryKeyIsReleased) {
    Components::KeyWatchdogTester tester;
    tester.testEveryKeyIsReleased();
}

TEST(Timeout, IdleCyclesDoNothing) {
    Components::KeyWatchdogTester tester;
    tester.testIdleCyclesDoNothing();
}

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}

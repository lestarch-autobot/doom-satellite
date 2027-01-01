// ======================================================================
// \title  KeyWatchdogTester.cpp
// \brief  cpp file for KeyWatchdog component test harness implementation class
// ======================================================================

#include "KeyWatchdogTester.hpp"

namespace Components {

static constexpr U32 TIMEOUT = KeyWatchdog::TIMEOUT_CYCLES;

KeyWatchdogTester::KeyWatchdogTester()
    : KeyWatchdogGTestBase("KeyWatchdogTester", KeyWatchdogTester::MAX_HISTORY_SIZE), component("KeyWatchdog") {
    this->initComponents();
    this->connectPorts();
}

KeyWatchdogTester::~KeyWatchdogTester() {}

// ----------------------------------------------------------------------
// Helpers
// ----------------------------------------------------------------------

void KeyWatchdogTester::press(Doom::DoomKey::T key) {
    this->invoke_to_keyDownIn(0, Doom::DoomKey(key));
}

void KeyWatchdogTester::release(Doom::DoomKey::T key) {
    this->invoke_to_keyUpIn(0, Doom::DoomKey(key));
}

void KeyWatchdogTester::cycles(U32 count) {
    for (U32 i = 0; i < count; i++) {
        this->invoke_to_schedIn(0, 0);
    }
}

void KeyWatchdogTester::expectForwarded(U32 downs, U32 ups) {
    ASSERT_from_keyDownOut_SIZE(downs);
    ASSERT_from_keyUpOut_SIZE(ups);
}

// ----------------------------------------------------------------------
// Tests
// ----------------------------------------------------------------------

void KeyWatchdogTester::testPressAndReleasePassThrough() {
    this->press(Doom::DoomKey::UP);
    this->expectForwarded(1, 0);
    ASSERT_from_keyDownOut(0, Doom::DoomKey(Doom::DoomKey::UP));
    this->cycles(1);
    ASSERT_TLM_KeysHeld_SIZE(1);
    ASSERT_TLM_KeysHeld(0, 1);

    this->release(Doom::DoomKey::UP);
    this->expectForwarded(1, 1);
    ASSERT_from_keyUpOut(0, Doom::DoomKey(Doom::DoomKey::UP));

    // A key released by its sender is not released a second time by the countdown
    this->cycles(2 * TIMEOUT);
    this->expectForwarded(1, 1);
    ASSERT_EVENTS_SIZE(0);
    ASSERT_TLM_KeysHeld_SIZE(2);
    ASSERT_TLM_KeysHeld(1, 0);
    ASSERT_TLM_KeyTimeouts_SIZE(1);  // update on change: only the first write (0) is emitted
    ASSERT_TLM_KeyTimeouts(0, 0);
}

void KeyWatchdogTester::testRepeatsAreAbsorbed() {
    this->press(Doom::DoomKey::FIRE);
    for (U32 i = 0; i < 10; i++) {
        this->press(Doom::DoomKey::FIRE);
    }
    this->expectForwarded(1, 0);
    this->cycles(1);
    ASSERT_TLM_KeyRepeats_SIZE(1);
    ASSERT_TLM_KeyRepeats(0, 10);
    ASSERT_TLM_KeysHeld(0, 1);
}

void KeyWatchdogTester::testTimeoutReleasesOnTheLastCycle() {
    this->press(Doom::DoomKey::UP);
    this->cycles(TIMEOUT - 1);
    this->expectForwarded(1, 0);
    ASSERT_EVENTS_SIZE(0);

    this->cycles(1);
    this->expectForwarded(1, 1);
    ASSERT_from_keyUpOut(0, Doom::DoomKey(Doom::DoomKey::UP));
    ASSERT_EVENTS_SIZE(1);
    ASSERT_EVENTS_KeysTimedOut_SIZE(1);
    ASSERT_EVENTS_KeysTimedOut(0, 1);
    ASSERT_TLM_KeyTimeouts_SIZE(2);
    ASSERT_TLM_KeyTimeouts(1, 1);
    ASSERT_TLM_KeysHeld_SIZE(2);
    ASSERT_TLM_KeysHeld(1, 0);

    // Released once only
    this->cycles(2 * TIMEOUT);
    this->expectForwarded(1, 1);
    ASSERT_EVENTS_SIZE(1);
}

void KeyWatchdogTester::testRepeatsKeepAKeyHeld() {
    this->press(Doom::DoomKey::UP);
    // The slowest repeat that still holds the key: one every TIMEOUT - 1 cycles, for 20 timeouts
    for (U32 i = 0; i < 20; i++) {
        this->cycles(TIMEOUT - 1);
        this->press(Doom::DoomKey::UP);
    }
    this->expectForwarded(1, 0);
    ASSERT_EVENTS_SIZE(0);

    // The countdown restarts from the last repeat, not from the first press
    this->cycles(TIMEOUT - 1);
    this->expectForwarded(1, 0);
    this->cycles(1);
    this->expectForwarded(1, 1);
    ASSERT_EVENTS_KeysTimedOut(0, 1);
}

void KeyWatchdogTester::testKeysTimeOutIndependently() {
    this->press(Doom::DoomKey::UP);
    this->press(Doom::DoomKey::FIRE);
    this->cycles(2);
    this->press(Doom::DoomKey::LEFT);
    this->cycles(TIMEOUT - 3);
    this->press(Doom::DoomKey::FIRE);  // only FIRE is repeated
    this->expectForwarded(3, 0);

    // UP, never repeated (for instance because its key-up was lost), goes first, on its own
    this->cycles(1);
    this->expectForwarded(3, 1);
    ASSERT_from_keyUpOut(0, Doom::DoomKey(Doom::DoomKey::UP));
    ASSERT_EVENTS_KeysTimedOut(0, 1);

    // LEFT was pressed two cycles later
    this->cycles(1);
    this->expectForwarded(3, 1);
    this->cycles(1);
    this->expectForwarded(3, 2);
    ASSERT_from_keyUpOut(1, Doom::DoomKey(Doom::DoomKey::LEFT));

    // FIRE lasts TIMEOUT cycles from its repeat
    this->cycles(TIMEOUT - 4);
    this->expectForwarded(3, 2);
    this->cycles(1);
    this->expectForwarded(3, 3);
    ASSERT_from_keyUpOut(2, Doom::DoomKey(Doom::DoomKey::FIRE));
    ASSERT_EVENTS_KeysTimedOut_SIZE(3);
    ASSERT_TLM_KeyTimeouts(3, 3);
}

void KeyWatchdogTester::testPressAfterTimeoutIsForwarded() {
    this->press(Doom::DoomKey::UP);
    this->cycles(TIMEOUT);
    this->expectForwarded(1, 1);

    // The sender came back still holding the key: its next repeat presses it again
    this->press(Doom::DoomKey::UP);
    this->expectForwarded(2, 1);
    this->press(Doom::DoomKey::UP);
    this->expectForwarded(2, 1);
    this->release(Doom::DoomKey::UP);
    this->expectForwarded(2, 2);
}

void KeyWatchdogTester::testUnheldKeyUpIsForwarded() {
    this->release(Doom::DoomKey::USE);
    this->expectForwarded(0, 1);
    ASSERT_from_keyUpOut(0, Doom::DoomKey(Doom::DoomKey::USE));
    this->cycles(2 * TIMEOUT);
    this->expectForwarded(0, 1);
    ASSERT_EVENTS_SIZE(0);
}

void KeyWatchdogTester::testInvalidCodeIsNotTracked() {
    // 'y' is deliberately not a DoomKey. The enum's constructors and deserializer refuse such a value, so one can
    // only come from a producer that writes the raw member, as the engine's own port-side check assumes.
    Doom::DoomKey quit;
    quit.e = static_cast<Doom::DoomKey::T>(0x79);
    ASSERT_FALSE(quit.isValid());
    this->invoke_to_keyDownIn(0, quit);
    this->invoke_to_keyDownIn(0, quit);
    // Both reach the engine, which rejects and reports them; neither is held here
    this->expectForwarded(2, 0);
    this->cycles(2 * TIMEOUT);
    this->expectForwarded(2, 0);
    ASSERT_EVENTS_SIZE(0);
    ASSERT_TLM_KeysHeld_SIZE(1);
    ASSERT_TLM_KeysHeld(0, 0);
    this->invoke_to_keyUpIn(0, quit);
    this->expectForwarded(2, 1);
}

void KeyWatchdogTester::testEveryKeyIsReleased() {
    U8 valid = 0;
    for (U32 code = 0; code < KeyWatchdog::KEY_CODES; code++) {
        if (Doom::DoomKey::isValid(static_cast<Doom::DoomKey::SerialType>(code))) {
            this->press(static_cast<Doom::DoomKey::T>(code));
            valid++;
        }
    }
    ASSERT_EQ(valid, 21);  // the Doom.DoomKey enumerators
    this->expectForwarded(valid, 0);
    this->cycles(TIMEOUT - 1);
    ASSERT_TLM_KeysHeld(0, valid);
    this->cycles(1);
    this->expectForwarded(valid, valid);
    // One event for the whole set, in ascending code order
    ASSERT_EVENTS_KeysTimedOut_SIZE(1);
    ASSERT_EVENTS_KeysTimedOut(0, valid);
    ASSERT_from_keyUpOut(0, Doom::DoomKey(Doom::DoomKey::TAB));
    ASSERT_from_keyUpOut(static_cast<U32>(valid - 1), Doom::DoomKey(Doom::DoomKey::PAUSE));
    ASSERT_TLM_KeysHeld(1, 0);
    ASSERT_TLM_KeyTimeouts(1, valid);
}

void KeyWatchdogTester::testIdleCyclesDoNothing() {
    this->cycles(10 * TIMEOUT);
    this->expectForwarded(0, 0);
    ASSERT_EVENTS_SIZE(0);
    ASSERT_TLM_SIZE(3);  // the first write of each channel
}

}  // namespace Components

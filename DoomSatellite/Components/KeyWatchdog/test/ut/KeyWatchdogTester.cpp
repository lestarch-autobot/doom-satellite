// ======================================================================
// \title  KeyWatchdogTester.cpp
// \brief  cpp file for KeyWatchdog component test harness implementation class
// ======================================================================

#include "KeyWatchdogTester.hpp"

#include <atomic>
#include <thread>

namespace Components {

static constexpr U32 TIMEOUT = KeyWatchdog::TIMEOUT_CYCLES;

KeyWatchdogTester::KeyWatchdogTester(const bool keyPortsOnly)
    : KeyWatchdogGTestBase("KeyWatchdogTester", KeyWatchdogTester::MAX_HISTORY_SIZE), component("KeyWatchdog"), m_down(), m_pressesWhileDown(0), m_downs(0), m_ups(0) {
    this->initComponents();
    if (keyPortsOnly) {
        this->connectKeyPorts();
    } else {
        this->connectPorts();
    }
}

void KeyWatchdogTester::connectKeyPorts() {
    this->connect_to_keyDownIn(0, this->component.get_keyDownIn_InputPort(0));
    this->connect_to_keyUpIn(0, this->component.get_keyUpIn_InputPort(0));
    this->connect_to_schedIn(0, this->component.get_schedIn_InputPort(0));
    this->component.set_keyDownOut_OutputPort(0, this->get_from_keyDownOut(0));
    this->component.set_keyUpOut_OutputPort(0, this->get_from_keyUpOut(0));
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

void KeyWatchdogTester::from_keyDownOut_handler(FwIndexType portNum, const Doom::DoomKey& key) {
    const U8 code = static_cast<U8>(key.e);
    if (this->m_down[code]) {
        this->m_pressesWhileDown++;
    }
    this->m_down[code] = true;
    this->m_downs++;
    if (this->m_downs <= MAX_HISTORY_SIZE) {
        this->pushFromPortEntry_keyDownOut(key);
    }
}

void KeyWatchdogTester::from_keyUpOut_handler(FwIndexType portNum, const Doom::DoomKey& key) {
    this->m_down[static_cast<U8>(key.e)] = false;
    this->m_ups++;
    if (this->m_ups <= MAX_HISTORY_SIZE) {
        this->pushFromPortEntry_keyUpOut(key);
    }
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

void KeyWatchdogTester::testTimedOutKeyStaysUpUntilReleased() {
    this->press(Doom::DoomKey::UP);
    this->cycles(TIMEOUT);
    this->expectForwarded(1, 1);

    // The sender came back still holding the key: its repeats do not press it again, however long they go on
    for (U32 i = 0; i < 3 * TIMEOUT; i++) {
        this->press(Doom::DoomKey::UP);
        this->cycles(1);
    }
    this->expectForwarded(1, 1);
    ASSERT_EVENTS_KeysTimedOut_SIZE(1);
    ASSERT_TLM_KeyRepeats_SIZE(3 * TIMEOUT + 1);  // 0, then every repeat
    ASSERT_TLM_KeyRepeats(3 * TIMEOUT, 3 * TIMEOUT);
    ASSERT_TLM_KeysHeld_SIZE(2);  // 1, then 0: a lapsed key is not held
    ASSERT_TLM_KeysHeld(1, 0);

    // It is let go and pressed again: that is a press
    this->release(Doom::DoomKey::UP);
    this->expectForwarded(1, 2);
    this->press(Doom::DoomKey::UP);
    this->expectForwarded(2, 2);
    this->press(Doom::DoomKey::UP);
    this->expectForwarded(2, 2);
    this->cycles(TIMEOUT);
    this->expectForwarded(2, 3);
    ASSERT_EVENTS_KeysTimedOut_SIZE(2);
}

void KeyWatchdogTester::testLateRepeatIsNotASecondPress() {
    // The keys whose second press does harm (PAUSE toggles, ENTER and USE act again), held through a gap in the
    // repeats one cycle longer than the longest the time-out tolerates, and through other keys' traffic
    const Doom::DoomKey::T keys[] = {Doom::DoomKey::PAUSE, Doom::DoomKey::ENTER, Doom::DoomKey::USE};
    for (const Doom::DoomKey::T key : keys) {
        this->press(key);
    }
    this->cycles(TIMEOUT);
    for (U32 i = 0; i < 2 * TIMEOUT; i++) {
        for (const Doom::DoomKey::T key : keys) {
            this->press(key);
        }
        this->press(Doom::DoomKey::FIRE);
        this->cycles(1);
    }
    this->expectForwarded(4, 3);  // the three, FIRE; the three timed out
    ASSERT_EQ(this->m_pressesWhileDown, 0U);
    for (const Doom::DoomKey::T key : keys) {
        ASSERT_FALSE(this->m_down[key]);
    }
    ASSERT_TRUE(this->m_down[Doom::DoomKey::FIRE]);
}

void KeyWatchdogTester::testTwoThreads() {
    // keyDownIn / keyUpIn arrive on the hub's thread while schedIn runs on the rate group's. Here both run flat out
    // for a fixed number of calls, which a thread sanitizer build checks for races; the assertions check that the
    // engine never sees a press of a key that is down, and that every key is up once the sender has stopped.
    // Events and telemetry are not connected in this test (keyPortsOnly).
    static constexpr U32 ROUNDS = 20000;
    const Doom::DoomKey::T keys[] = {Doom::DoomKey::UP, Doom::DoomKey::FIRE, Doom::DoomKey::USE, Doom::DoomKey::PAUSE};
    std::atomic<bool> stop(false);
    std::thread rateGroup([this, &stop]() {
        while (!stop.load()) {
            this->invoke_to_schedIn(0, 0);
            std::this_thread::yield();  // the mutex is not fair: without this the sender can starve
        }
    });
    for (U32 round = 0; round < ROUNDS; round++) {
        const Doom::DoomKey key(keys[round % 4]);
        this->invoke_to_keyDownIn(0, key);
        this->invoke_to_keyDownIn(0, key);
        if ((round % 3) != 0) {  // one key-up in three is lost
            this->invoke_to_keyUpIn(0, key);
        }
    }
    stop.store(true);
    rateGroup.join();
    ASSERT_EQ(this->m_pressesWhileDown, 0U);
    ASSERT_GT(this->m_downs, 0U);

    // The sender is gone: every key is up within the time-out
    for (U32 i = 0; i < TIMEOUT; i++) {
        this->invoke_to_schedIn(0, 0);
    }
    for (const Doom::DoomKey::T key : keys) {
        ASSERT_FALSE(this->m_down[key]);
    }
    const U32 ups = this->m_ups;
    for (U32 i = 0; i < 2 * TIMEOUT; i++) {
        this->invoke_to_schedIn(0, 0);
    }
    ASSERT_EQ(this->m_ups, ups);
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

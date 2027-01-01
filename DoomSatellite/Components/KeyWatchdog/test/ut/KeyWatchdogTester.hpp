// ======================================================================
// \title  KeyWatchdogTester.hpp
// \brief  hpp file for KeyWatchdog component test harness implementation class
// ======================================================================

#ifndef Components_KeyWatchdogTester_HPP
#define Components_KeyWatchdogTester_HPP

#include "DoomSatellite/Components/KeyWatchdog/KeyWatchdog.hpp"
#include "DoomSatellite/Components/KeyWatchdog/KeyWatchdogGTestBase.hpp"

namespace Components {

class KeyWatchdogTester final : public KeyWatchdogGTestBase {
  public:
    static constexpr FwSizeType MAX_HISTORY_SIZE = 64;
    static constexpr FwEnumStoreType TEST_INSTANCE_ID = 0;

    //! With keyPortsOnly the events and telemetry are left unconnected: their histories in the test base class are
    //! bounded and not made for a second thread
    explicit KeyWatchdogTester(bool keyPortsOnly = false);
    ~KeyWatchdogTester();

    void testPressAndReleasePassThrough();
    void testRepeatsAreAbsorbed();
    void testTimeoutReleasesOnTheLastCycle();
    void testRepeatsKeepAKeyHeld();
    void testKeysTimeOutIndependently();
    void testTimedOutKeyStaysUpUntilReleased();
    void testLateRepeatIsNotASecondPress();
    void testTwoThreads();
    void testUnheldKeyUpIsForwarded();
    void testInvalidCodeIsNotTracked();
    void testEveryKeyIsReleased();
    void testIdleCyclesDoNothing();

  private:
    void connectPorts();
    void connectKeyPorts();
    void initComponents();

    void press(Doom::DoomKey::T key);
    void release(Doom::DoomKey::T key);
    void cycles(U32 count);
    //! Check the key-downs and key-ups forwarded so far, and the key of the last one of each
    void expectForwarded(U32 downs, U32 ups);

    void from_keyDownOut_handler(FwIndexType portNum, const Doom::DoomKey& key) override;
    void from_keyUpOut_handler(FwIndexType portNum, const Doom::DoomKey& key) override;

    KeyWatchdog component;
    //! What the engine would hold, from the forwarded calls. The watchdog makes them with its mutex held, so they
    //! arrive one at a time even with two threads.
    bool m_down[KeyWatchdog::KEY_CODES];
    U32 m_pressesWhileDown;  //!< Key-downs forwarded for a key that was already down
    U32 m_downs;
    U32 m_ups;
};

}  // namespace Components

#endif

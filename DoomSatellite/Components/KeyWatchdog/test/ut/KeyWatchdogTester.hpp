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

    KeyWatchdogTester();
    ~KeyWatchdogTester();

    void testPressAndReleasePassThrough();
    void testRepeatsAreAbsorbed();
    void testTimeoutReleasesOnTheLastCycle();
    void testRepeatsKeepAKeyHeld();
    void testKeysTimeOutIndependently();
    void testPressAfterTimeoutIsForwarded();
    void testUnheldKeyUpIsForwarded();
    void testInvalidCodeIsNotTracked();
    void testEveryKeyIsReleased();
    void testIdleCyclesDoNothing();

  private:
    void connectPorts();
    void initComponents();

    void press(Doom::DoomKey::T key);
    void release(Doom::DoomKey::T key);
    void cycles(U32 count);
    //! Check the key-downs and key-ups forwarded so far, and the key of the last one of each
    void expectForwarded(U32 downs, U32 ups);

    KeyWatchdog component;
};

}  // namespace Components

#endif

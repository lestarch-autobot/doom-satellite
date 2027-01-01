// ======================================================================
// \title  KeyWatchdog.hpp
// \brief  Releases held DOOM keys whose sender has gone quiet
// ======================================================================

#ifndef Components_KeyWatchdog_HPP
#define Components_KeyWatchdog_HPP

#include "DoomSatellite/Components/KeyWatchdog/KeyWatchdogComponentAc.hpp"
#include "Os/Mutex.hpp"

namespace Components {

class KeyWatchdog final : public KeyWatchdogComponentBase {
  public:
    //! schedIn cycles a held key survives without a repeat of its key-down. The key is released on the
    //! TIMEOUT_CYCLES-th cycle after its last key-down, i.e. after more than TIMEOUT_CYCLES - 1 and at most
    //! TIMEOUT_CYCLES periods of silence (see docs/sdd.md for the choice).
    static constexpr U8 TIMEOUT_CYCLES = 10;

    //! m_remaining of a key that timed out: it stays up, and its key-downs are not forwarded, until its key-up
    //! arrives. A sender still holding it would otherwise press it a second time with its next repeat.
    static constexpr U8 LAPSED = 0xFF;

    //! One countdown per possible U8 key code
    static constexpr FwSizeType KEY_CODES = 256;

    explicit KeyWatchdog(const char* const compName);
    ~KeyWatchdog();

  private:
    void keyDownIn_handler(FwIndexType portNum, const Doom::DoomKey& key) override;
    void keyUpIn_handler(FwIndexType portNum, const Doom::DoomKey& key) override;
    void schedIn_handler(FwIndexType portNum, U32 context) override;

    //! Guards every member below and is held across the key output calls, so the order of the events the engine
    //! sees matches the order of the state changes made by the sender's thread and the rate group's
    Os::Mutex m_lock;
    U8 m_remaining[KEY_CODES];  //!< Cycles left before the key with this code is released; 0 = up, LAPSED
    U8 m_held;                  //!< Entries of m_remaining that are counting down
    U32 m_timeouts;             //!< Keys released by the countdown
    U32 m_repeats;              //!< Key-downs received and not forwarded: for keys already held or lapsed
};

}  // namespace Components

#endif

// ======================================================================
// \title  KeyWatchdog.cpp
// \brief  Releases held DOOM keys whose sender has gone quiet
// ======================================================================

#include "DoomSatellite/Components/KeyWatchdog/KeyWatchdog.hpp"

#include <cstring>

#include "Fw/Types/Assert.hpp"

namespace Components {

constexpr U8 KeyWatchdog::TIMEOUT_CYCLES;
constexpr U8 KeyWatchdog::LAPSED;

static_assert(KeyWatchdog::TIMEOUT_CYCLES > 0 && KeyWatchdog::TIMEOUT_CYCLES < KeyWatchdog::LAPSED,
              "countdown values must not reach the LAPSED mark");
constexpr FwSizeType KeyWatchdog::KEY_CODES;

KeyWatchdog::KeyWatchdog(const char* const compName)
    : KeyWatchdogComponentBase(compName), m_lock(), m_held(0), m_timeouts(0), m_repeats(0) {
    (void)::memset(this->m_remaining, 0, sizeof(this->m_remaining));
}

KeyWatchdog::~KeyWatchdog() {}

void KeyWatchdog::keyDownIn_handler(FwIndexType portNum, const Doom::DoomKey& key) {
    const U8 code = static_cast<U8>(key.e);
    Os::ScopeLock lock(this->m_lock);
    // A code outside Doom.DoomKey cannot arrive over the hub (deserialization refuses it) and is never held by the
    // engine, which rejects it with its own event: it is passed on for that report and not tracked
    if (key.isValid()) {
        const U8 remaining = this->m_remaining[code];
        if (remaining == LAPSED) {
            // Repeat of a key that timed out: its sender was away too long and is back, still holding it. The key
            // stays up until the sender lets go: pressing it now would be a second press nobody made.
            this->m_repeats++;
            return;
        }
        this->m_remaining[code] = TIMEOUT_CYCLES;
        if (remaining != 0) {
            // Repeat of a held key: restart its countdown only. Forwarding it would press the key again, which
            // repeats the action in the engine's menus and fills its 64-entry key queue.
            this->m_repeats++;
            return;
        }
        this->m_held++;
    }
    if (this->isConnected_keyDownOut_OutputPort(0)) {
        this->keyDownOut_out(0, key);
    }
}

void KeyWatchdog::keyUpIn_handler(FwIndexType portNum, const Doom::DoomKey& key) {
    const U8 code = static_cast<U8>(key.e);
    Os::ScopeLock lock(this->m_lock);
    if (this->m_remaining[code] == LAPSED) {
        this->m_remaining[code] = 0;
    } else if (this->m_remaining[code] != 0) {
        this->m_remaining[code] = 0;
        FW_ASSERT(this->m_held > 0);
        this->m_held--;
    }
    // Always forwarded, held here or not: a key-up for a key that is already up is harmless to the engine, and a
    // key-up withheld in error would leave a key down
    if (this->isConnected_keyUpOut_OutputPort(0)) {
        this->keyUpOut_out(0, key);
    }
}

void KeyWatchdog::schedIn_handler(FwIndexType portNum, U32 context) {
    U8 released = 0;
    U8 held = 0;
    U32 timeouts = 0;
    U32 repeats = 0;
    {
        Os::ScopeLock lock(this->m_lock);
        for (FwSizeType code = 0; (this->m_held > released) && (code < KEY_CODES); code++) {
            if ((this->m_remaining[code] == 0) || (this->m_remaining[code] == LAPSED)) {
                continue;
            }
            this->m_remaining[code]--;
            if (this->m_remaining[code] == 0) {
                this->m_remaining[code] = LAPSED;
                released++;
                if (this->isConnected_keyUpOut_OutputPort(0)) {
                    this->keyUpOut_out(0, Doom::DoomKey(static_cast<Doom::DoomKey::T>(code)));
                }
            }
        }
        FW_ASSERT(this->m_held >= released, this->m_held, released);
        this->m_held = static_cast<U8>(this->m_held - released);
        this->m_timeouts += released;
        held = this->m_held;
        timeouts = this->m_timeouts;
        repeats = this->m_repeats;
    }
    if (released > 0) {
        this->log_WARNING_HI_KeysTimedOut(released);
    }
    this->tlmWrite_KeysHeld(held);
    this->tlmWrite_KeyTimeouts(timeouts);
    this->tlmWrite_KeyRepeats(repeats);
}

}  // namespace Components

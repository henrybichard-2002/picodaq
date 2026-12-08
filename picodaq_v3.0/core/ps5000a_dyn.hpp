// Runtime-loaded PicoScope 5000A API. No SDK headers or import libs needed at
// build time; ps5000a.dll is resolved when the device is opened.
#pragma once
#include <cstdint>
#include <string>
#ifndef NOMINMAX
#define NOMINMAX
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

namespace pico {

using STATUS = uint32_t;
constexpr STATUS OK = 0;
constexpr STATUS POWER_NOT_CONNECTED = 282;
constexpr STATUS USB3_ON_NON_USB3 = 286;
constexpr STATUS DEVICE_IN_USE = 3;

enum Channel { CH_A = 0, CH_B = 1, CH_C = 2, CH_D = 3 };
enum Coupling { AC = 0, DC = 1 };
enum Direction { ABOVE = 0, BELOW = 1, RISING = 2, FALLING = 3 };

inline double range_mv(int r) {
    static const double t[] = {10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000};
    return (r >= 0 && r < 12) ? t[r] : 2000;
}

#pragma pack(push, 1)
struct TrigProps { int16_t upper; uint16_t upperHyst; int16_t lower; uint16_t lowerHyst; int32_t channel; int32_t mode; };
struct TrigCond { int32_t state[8]; };  // A,B,C,D,ext,aux,pulse-width,digital: 0 = don't care, 1 = true, 2 = false
#pragma pack(pop)

struct Api {
    HMODULE lib = nullptr;
    STATUS (__stdcall *OpenUnit)(int16_t*, int8_t*, int) = nullptr;
    STATUS (__stdcall *ChangePowerSource)(int16_t, STATUS) = nullptr;
    STATUS (__stdcall *CloseUnit)(int16_t) = nullptr;
    STATUS (__stdcall *Stop)(int16_t) = nullptr;
    STATUS (__stdcall *SetChannel)(int16_t, int, int16_t, int, int, float) = nullptr;
    STATUS (__stdcall *MaximumValue)(int16_t, int16_t*) = nullptr;
    STATUS (__stdcall *SetSimpleTrigger)(int16_t, int16_t, int, int16_t, int, uint32_t, int16_t) = nullptr;
    STATUS (__stdcall *GetTimebase2)(int16_t, uint32_t, int32_t, float*, int32_t*, uint32_t) = nullptr;
    STATUS (__stdcall *MemorySegments)(int16_t, uint32_t, int32_t*) = nullptr;
    STATUS (__stdcall *SetNoOfCaptures)(int16_t, uint32_t) = nullptr;
    STATUS (__stdcall *GetNoOfCaptures)(int16_t, uint32_t*) = nullptr;
    STATUS (__stdcall *SetDataBuffer)(int16_t, int, int16_t*, int32_t, uint32_t, int) = nullptr;
    STATUS (__stdcall *RunBlock)(int16_t, int32_t, int32_t, uint32_t, int32_t*, uint32_t, void*, void*) = nullptr;
    STATUS (__stdcall *IsReady)(int16_t, int16_t*) = nullptr;
    STATUS (__stdcall *GetValuesBulk)(int16_t, uint32_t*, uint32_t, uint32_t, uint32_t, int, int16_t*) = nullptr;
    STATUS (__stdcall *SetTrigProps)(int16_t, TrigProps*, int16_t, int16_t, int32_t) = nullptr;
    STATUS (__stdcall *SetTrigCondV2)(int16_t, TrigCond*, int16_t, uint32_t) = nullptr;
    STATUS (__stdcall *SetTrigDir)(int16_t, int, int, int, int, int, int) = nullptr;
    STATUS (__stdcall *GetTriggerTimeBulk64)(int16_t, int64_t*, int*, uint32_t, uint32_t) = nullptr;

    template <class F> bool load(F& f, const char* name) {
        f = reinterpret_cast<F>(GetProcAddress(lib, name));
        return f != nullptr;
    }

    bool init(std::string& err) {
        if (lib) return true;
        lib = LoadLibraryA("ps5000a.dll");
        if (!lib) { err = "ps5000a.dll not found (install PicoSDK / PicoScope 7)"; return false; }
        bool ok = load(OpenUnit, "ps5000aOpenUnit") && load(ChangePowerSource, "ps5000aChangePowerSource") &&
                  load(CloseUnit, "ps5000aCloseUnit") && load(Stop, "ps5000aStop") &&
                  load(SetChannel, "ps5000aSetChannel") && load(MaximumValue, "ps5000aMaximumValue") &&
                  load(SetSimpleTrigger, "ps5000aSetSimpleTrigger") && load(GetTimebase2, "ps5000aGetTimebase2") &&
                  load(MemorySegments, "ps5000aMemorySegments") && load(SetNoOfCaptures, "ps5000aSetNoOfCaptures") &&
                  load(GetNoOfCaptures, "ps5000aGetNoOfCaptures") && load(SetDataBuffer, "ps5000aSetDataBuffer") &&
                  load(RunBlock, "ps5000aRunBlock") && load(IsReady, "ps5000aIsReady") &&
                  load(GetValuesBulk, "ps5000aGetValuesBulk") &&
                  load(GetTriggerTimeBulk64, "ps5000aGetValuesTriggerTimeOffsetBulk64");
        // optional: independent per-channel (OR) triggering; absence just disables multi-channel trigger
        load(SetTrigProps, "ps5000aSetTriggerChannelProperties");
        load(SetTrigCondV2, "ps5000aSetTriggerChannelConditionsV2");
        load(SetTrigDir, "ps5000aSetTriggerChannelDirections");
        if (!ok) { err = "ps5000a.dll is missing expected exports"; FreeLibrary(lib); lib = nullptr; }
        return ok;
    }
};

}  // namespace pico

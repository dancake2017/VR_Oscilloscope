# VR Oscilloscope

A live oscilloscope for comparing a raw variable-reluctance (VR) crank sensor
signal with the conditioned crank signal the ECU actually receives.

It was built to answer one question before fitting spark hardware: **which
edge of the VR waveform does the conditioner trigger on, and is the sensor
wired the right way round?** The target is a MEGA144 H7 ECU (STM32H743) fitted
to a Speeduino v0.4 board with a MAX9926-based dual VR conditioner, reading a
60-2 trigger wheel.

> **Status:** the firmware compiles and the display has been tested on
> simulated data only. It has not yet been run on real hardware, so expect
> some first-run debugging.

![Display running on simulated data](docs/screenshot.jpg)

## How it works

- **Test firmware** (`vr_scope_mega144/`) temporarily *replaces* the ECU
  firmware. It samples the VR+ wire, the VR− wire (12-bit each) and the
  conditioned crank input pin at the same instant, 50,000 times a second, and
  streams them over USB. All engine outputs are held off while it runs.
- **`scope.py`** reads that stream and serves a live display at
  <http://localhost:8765>.
- **The display** shows VR+ minus VR− (what the conditioner sees), with the
  crank input drawn underneath on the same clock, so the timing between them
  is exact.

Display features:

- Readouts of what the VR signal is doing (voltage, rising or falling) at the
  moment the crank input goes high and goes low
- Sensor polarity check with a **WRONG POLARITY** warning if VR+ and VR− look
  swapped
- rpm, peak-to-peak, crank edges between gaps (58 expected), clipping warning
- Trigger on the missing-tooth gap, the crank input, or a VR level
- Views of VR+ − VR−, or either wire on its own
- Software correction for the Speeduino board's input filter capacitors
- CSV export of the captured window

## Wiring

Everything connects through the Speeduino's IDC40 connector; the ECU hardware
is not modified. The sensor wires stay connected to the conditioner exactly as
before and are *tapped* through 4.7k resistors into the TPS and O2 inputs.

![VR scope input circuit](docs/input_circuit.svg)

![IDC40 pins used by the scope](docs/idc40_pinout.svg)

| Part | Value | Quantity | Notes |
|---|---|---|---|
| R1, R4 | 4.7k | 2 | series resistors, one per sensor wire |
| R2, R3, R5, R6 | 220 Ω | 4 | bias each analog input to 2.5 V |
| optional | 2.2k | 2 | replace R1/R4 if the trace is too small; set Probe ÷ to 21 |

Use 1% metal-film through-hole resistors (0.25 W is fine for testing up to a
few thousand rpm). Matching the two channels matters more than exact values.

TPS and O2 are used rather than CLT/IAT because they have no pull-up on the
Speeduino board, which allows a low-impedance bias network and keeps the delay
from the board's input filter (0.1 µF, 470 Ω, 0.22 µF) as small as possible.
CLT/IAT carry a fixed 2.49k pull-up and roughly double that delay.

### Speeduino v0.4 physical layout

All of the v0.4 board's I/O except the 12 V feed comes out on one 40-pin IDC
connector; the pinout is the same on every v0.4 revision. An annotated photo
of the board is on the
[Speeduino wiki](https://wiki.speeduino.com/en/boards/V04#physical-layout).
Pins marked **●** are used by the scope.

| Pin | Function | | Pin | Function |
|---|---|---|---|---|
| 1 | Injector 1 (1/2) | | 21 ● | O2 sensor — **scope VR−** |
| 2 | Injector 2 (1/2) | | 22 ● | TPS input — **scope VR+** |
| 3 | Injector 3 (1/2) | | 23 ● | Ground |
| 4 | Injector 3 (2/2) | | 24 | Cam input / VR2+ |
| 5 | Injector 4 (1/2) | | 25 ● | Crank input / VR1+ — **tapped** |
| 6 | Injector 4 (2/2) | | 26 | VR2− (not used for Hall sensors) |
| 7 | Ignition 1 | | 27 ● | VR1− (not used for Hall sensors) — **tapped** |
| 8 | Ignition 4 | | 28 ● | 5V |
| 9 ● | Ground | | 29 | Idle stepper 2B |
| 10 ● | Ground | | 30 | Idle stepper 2A |
| 11 | MAP sensor (0–5 V) | | 31 | Idle stepper 1A |
| 12 ● | Ground | | 32 | Idle stepper 1B |
| 13 ● | 5V | | 33 | Ignition 3 |
| 14 | Proto area 1 (0.4.4b+: flex sensor) | | 34 | Ignition 2 |
| 15 | Proto area 2 (0.4.4b+: fan) | | 35 | Boost |
| 16 | Proto area 3 (0.4.4b+: fuel pump) | | 36 | Idle 2 (3-wire idle valves) |
| 17 | Proto area 4 (0.4.4b+: tachometer) | | 37 | PWM idle |
| 18 | Proto area 5 (0.4.4b+: clutch) | | 38 | VVT |
| 19 | Coolant (CLT) | | 39 | Injector 2 (2/2) |
| 20 | Inlet air temp (IAT) | | 40 | Injector 1 (2/2) |

Injectors have two pins each (1/2 and 2/2) to spread the current; see the
wiki for semi-sequential and batch wiring. Pinout source:
[Speeduino wiki, V0.4 board](https://wiki.speeduino.com/en/boards/V04).

### Is it safe for the analog inputs?

Each analog pin sits at 2.5 V through 110 Ω, and the 4.7k divides the sensor
voltage by about 44. Assuming a 100 V peak sensor signal (more than an
inductive crank sensor of this kind makes in practice):

| Situation | Voltage at IDC 21 / 22 |
|---|---|
| Normal: each wire carries about half the signal | 1.35 – 3.65 V |
| Fault: one wire carries the whole signal | 0.2 – 4.8 V |
| ECU off while the engine runs | about ±2.3 V around 0 V, clamped by the board's protection diodes |

The real risks are wiring mistakes, so before connecting the sensor taps:

1. Measure every resistor (1% colour codes: 220 Ω red-red-black-black-brown,
   4.7k yellow-violet-black-brown-brown).
2. **Unplug anything else on IDC 21 and 22** — TPS sensor, O2 sensor and
   especially any wideband controller output.
3. Build the network right at the IDC connector, with 12 V off and USB
   unplugged.
4. Fit the bias resistors first. Key on, engine off: IDC 21 and 22 should both
   read about 2.5 V to ground.
5. Key off, connect the taps, then check IDC 25 → 22 and IDC 27 → 21 read
   about 4.7–4.8k.
6. With the normal ECU firmware, start the engine and confirm the ECU still
   shows steady rpm and sync.

### Why tapping both wires

A VR sensor is a floating coil: its output is the voltage *between* its two
wires, and the MAX9926 conditioner reads it differentially with no ground
reference. Measuring one wire against ground would show only part of the
signal, so both wires are sampled and subtracted. The 2.5 V bias moves both
wires together, which the conditioner ignores.

## Firmware

| Signal | Speeduino | Mega pin | STM32 pin |
|---|---|---|---|
| Crank input (conditioned) | crank | D19 | PD3 |
| VR+ | TPS input, IDC 22 | A2 | PA2 (ADC1) |
| VR− | O2 input, IDC 21 | A8 | PB0 (ADC2) |

Build with the Arduino IDE or `arduino-cli` and the STMicroelectronics STM32
core: board **Generic H743ZITx**, USB support **CDC (generic Serial)**.

```bash
arduino-cli compile --fqbn "STMicroelectronics:stm32:GenH7:pnum=GENERIC_H743ZITX,usb=CDCgen,xusb=FS" --output-dir build_mega144 vr_scope_mega144
```

Prebuilt images are in `build_mega144/` (`.hex`, and `.bin` for address
`0x08000000`).

Stream format, four bytes per sample (only the first has bit 7 set):

```
0x80 | crank << 6 | VR+ >> 7,   VR+ & 0x7F,   VR− >> 7,   VR− & 0x7F
```

### Flashing and going back

**Flashing replaces your ECU firmware and tune.** Take a full-chip backup first.

1. Put the ECU into the STM32 USB bootloader (DFU, `0483:DF11`) and flash
   `build_mega144/vr_scope_mega144.ino.hex`. For epicEFI firmware, the
   bundle's `epicefi_flash` takes a full backup, can flash a `.hex`, and puts
   the backup back with `--restore`.
2. To return: `python scope.py --dfu` sends the test firmware back to the
   bootloader, then restore your backup.

The clock runs from the chip's internal oscillator, so the sample rate (and
rpm) is accurate to about 1%.

## PC software

Needs Python 3 and pyserial (`pip install pyserial`).

```bash
python scope.py                    # MEGA144 test firmware, auto-detect the port
python scope.py --port COM5        # use a specific port
python scope.py --sim              # simulated 60-2 signal, no hardware
python scope.py --sim --sim-reversed   # simulated, sensor wires swapped
python scope.py --dfu              # reboot the test firmware into DFU
python scope.py --device arduino   # the older Arduino Uno/Nano sketch
```

Then open <http://localhost:8765>.

Display settings that depend on your resistors:

- **Probe ÷** — how much the network divides the sensor voltage. 45 for 4.7k
  with 220 Ω bias.
- **Network Ω** — resistance the network presents at the IDC pin
  (220 ‖ 220 ‖ 4.7k = 107.5 Ω), used by "Undo input filter".

## Polarity

A tooth approaching the sensor gives a positive swing on VR+ relative to VR−,
and a tooth leaving gives a negative one. The display checks this from the
shape of the missing-tooth gap: with correct wiring the first swing after the
gap is positive. If it is negative, the **WRONG POLARITY** banner appears and
the conditioner is probably timing off the wrong zero crossing.

## Known limitations

- The MEGA144's own analog input scaling (÷1.47 to 3.3 V) is taken from the
  rusEFI board configuration, not a schematic, so voltages are approximate.
- The input filter correction uses nominal capacitor values; tolerances leave
  an estimated 5–10° (of one tooth cycle) timing error — enough to tell edges
  apart, not for fine timing.
- The MAX9926 edge behaviour described above has not been checked against its
  datasheet.
- Untested on hardware.

## Also in this repo

- `vr_scope_fw/` — an earlier version for an Arduino Uno/Nano: one 10-bit
  channel at 38.5 kS/s plus a digital sync input on D2. Superseded by the
  MEGA144 firmware.
- `scope.py --ecu` can also overlay the epicEFI tooth logger via `ts_shim`
  when the ECU runs its normal firmware (lined up on the missing-tooth gap,
  not time-synced).

## Licence

GNU General Public License v3.0 — see [LICENSE](LICENSE).

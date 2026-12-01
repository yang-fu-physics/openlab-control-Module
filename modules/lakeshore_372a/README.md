# Lake Shore 372A Measurement Module

This module controls one Model 372/372A measurement input scanner through a
VISA GPIB resource. It requires a locally installed VISA implementation such
as NI-VISA or Keysight VISA.

## Framework dependency status

PyVISA and typing_extensions are shared framework dependencies provided directly
by OpenLab Control and are not repeated in the module manifest. All modules use
the core's locked Python dependencies.

The VISA vendor implementation itself is a system driver, not a Python wheel.
Install and configure NI-VISA or Keysight VISA separately on the instrument
computer; that operation is outside OpenLab Control.

## Measurement order

The dynamic `slots` property returns the enabled R1-R4 logical slots.
After `on_event("run_start", ...)`, the core freezes those slots and invokes
this backend once for each current slot. When another scanner is enabled, R1 is
aligned with its CH1, R2 with CH2, and so on; each logical channel remains one
DAT row. For the current slot, the module:

1. enables/configures the selected physical input (1-16) while keeping its
   excitation shunted;
2. sends and verifies `SCAN <channel>,0`, then unshunts and verifies the
   selected input;
3. waits the configured change-pause time;
4. asks the OpenLab core for a fresh primary temperature/field snapshot;
5. waits the configured filter-settle time;
6. asks for a second fresh system snapshot and reads `RDGR?`, `QRDG?`,
   `RDGPWR?`, and `RDGST?`;
7. writes one row for that slot, with the other R/phase/current/status slots
   blank;
8. shunts excitation immediately by default, including Stop/Error paths.

Temperature is normalized to kelvin and field to oersted before averaging.
The ordinary OpenLab system columns still contain the live values at row-write
time; `TemperatureAverage(K)` and `FieldAverage(Oe)` contain the requested
two-snapshot averages.

The snapshot order is **Change Pause → first snapshot → Filter Settle → second
snapshot**. The configured Filter Settle duration is used for this measurement
window even when the instrument filter is disabled. There is no separate Scan
Dwell setting. The required autoscan dwell field in `INSET` uses the same Filter
Settle value without adding another wait. `INSET` also configures input enable,
Change Pause, curve and temperature coefficient. OpenLab selects channels itself
using `SCAN <channel>,0`, keeping instrument autoscanning off.

`PhaseN` is `atan2(QRDG, RDGR)` in degrees. In current mode, `CurrentN` is the
configured nominal excitation current. In voltage mode it is estimated from
the reported excitation power and the dissipative resistance.

The per-row `StatusCode` column contains integers only:

- `0`: normal;
- `1`: overrange from any non-compliance `RDGST?` bit;
- `2`: current-source compliance from the `CS OVL` bit;
- `3`: invalid/non-finite measurement reply or invalid current calculation.

If several conditions occur together, code 3 takes priority because the
measurement cannot be trusted; otherwise `CS OVL` takes priority over the
other `RDGST?` bits, so a mixed status is code 2 rather than code 1.

Over-range and over-compliance are recoverable module Warnings and therefore
do not stop the SEQ. Every nonzero status emits a sparse row containing the
temperature/field averages and `StatusCode`, but leaves that slot's
`R/Phase/Current` fields empty; all unmeasured slots are empty as well. A
malformed/non-finite reply or invalid current calculation additionally shunts
that input. The module raises a deduplicated Warning and continues with the
next slot while channel and safety state remain known. Exhausted GPIB retries,
an uncertain write, invalid settings readback, stale system snapshots, identity
mismatch, or unconfirmed shunt are system Errors and stop the SEQ.

Only transport errors (OS/VISA I/O failures) trigger bounded reconnection.
Invalid replies and driver exceptions are handled directly without reconnecting.
If identity verification fails after a genuine communication failure, retries
stop immediately and the identity error is reported directly.

## Safety and first hardware test

- Enable calls `open(api)` and reads the core's confirmed Measurement resource
  table only; it does not enumerate VISA, connect, or apply saved settings.
- Apply Settings verifies `*IDN?`, configures only the four selected physical
  inputs, reads every setting back, and leaves excitation shunted.
- Each scan switch and excitation-shunt change is read back before a value is
  accepted.
- At least one slot must be enabled and all four physical channel selections
  must be unique.
- The Settings page disables resistance ranges that Figure 1-16 marks
  unavailable for the selected current or voltage excitation. A user
  excitation change moves an incompatible old selection to the nearest
  available range. Loaded settings are preserved for review and never block
  Enable or Test Connection. Apply rejects an incompatible Enabled slot before
  opening the instrument; an incompatible Disabled slot is kept disabled and
  shunted with a temporary compatible instrument value without altering its
  saved setting.
- The estimated scan duration must fit inside the core module operation
  timeout.
- The `run_end` event for completed/Stop/Error shunts all enabled configured
  inputs. `close(api)` on Disable/application exit also releases VISA resources.

Before connecting a sample, verify the GPIB address and commands with the
instrument disconnected from sensitive sensors, then test the smallest safe
excitation and the physical emergency procedure. This software behavior is
not a substitute for hardware interlocks.

Implementation commands and status bits were checked against the uploaded
Lake Shore Model 372 AC Resistance Bridge and Temperature Controller manual,
Figure 1-16, section 2.5.5.1, and interface-command pages 162, 165-168, 172,
and 174-175. A real instrument has not yet been connected, so this module
remains beta hardware support.

package main

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"
)

// suspendSettleDelay is how long to let the wireless interface and kernel wakeup
// sources settle after disabling Wi-Fi before writing to /sys/power/state.
// Variable for tests.
var suspendSettleDelay = 2 * time.Second

// Sysfs wakealarm and power-state nodes. On the PW5 (BD71828 RTC) the kernel
// wakealarm is the reliable wake source; powerd's rtcWakeup is only writable
// inside its readyToSuspend window and adds a ~60s delay, so we drive the
// kernel directly.
var (
	sysfsWakeAlarmPath = "/sys/class/rtc/rtc0/wakealarm"
	powerStatePath     = "/sys/power/state"
)

// minSuspendInterval is the shortest poll interval at which we bother to
// suspend. Below this, the ~15-25s suspend/resume round-trip (RTC relock, EPDC
// refresh, Wi-Fi re-association) costs more than it saves, so we stay awake.
var minSuspendInterval = 120 * time.Second

// setWireless toggles the Wi-Fi radio. Disabling it is REQUIRED before a direct
// suspend: an associated interface holds the "WLAN timeout" wakeup source, which
// makes /sys/power/state return EBUSY.
func (tc *TrackerClient) setWireless(on bool) {
	val := "0"
	if on {
		val = "1"
	}
	lipcSet("com.lab126.cmd", "wirelessEnable", val)
}

// armSysfsWake programs the hardware RTC to fire in `in` seconds. The alarm must
// be cleared (0) before setting +N on this kernel.
func (tc *TrackerClient) armSysfsWake(in time.Duration) bool {
	secs := int(in.Seconds())
	if secs < 1 {
		secs = 1
	}
	_ = osWriteFile(sysfsWakeAlarmPath, []byte("0"), 0644)
	if err := osWriteFile(sysfsWakeAlarmPath, []byte("+"+strconv.Itoa(secs)), 0644); err != nil {
		return false
	}
	return true
}

// wallNowFn returns the current wall-clock time with any monotonic clock
// reading stripped via Round(0). On Linux, Go's monotonic clock (CLOCK_MONOTONIC)
// pauses during suspend-to-RAM, so elapsed durations and deadlines spanning
// /sys/power/state suspend must compare wall-clock timestamps. Seam for tests.
var wallNowFn = func() time.Time {
	return time.Now().Round(0)
}

// enterSuspend writes "mem" to /sys/power/state. It blocks until the device
// resumes (RTC alarm or user input), returning the elapsed wall-clock time.
// On failure it returns the error.
func (tc *TrackerClient) enterSuspend() (time.Duration, error) {
	start := wallNowFn()
	err := osWriteFile(powerStatePath, []byte("mem"), 0644)
	elapsed := wallNowFn().Sub(start)
	if elapsed < 0 {
		elapsed = 0
	}
	return elapsed, err
}

// rtcAlarmStillArmed reports whether the RTC wake alarm is still programmed after
// a resume. A fired alarm clears itself, so "still armed" means the RTC did NOT
// wake us -- a person did (touch/power). This is the decisive wake-reason signal.
func (tc *TrackerClient) rtcAlarmStillArmed() bool {
	b, err := osReadFile(sysfsWakeAlarmPath)
	if err != nil {
		return false
	}
	v := strings.TrimSpace(string(b))
	return v != "" && v != "0"
}

// disarmRTC clears the wake alarm (used after a non-RTC wake so a stale alarm
// can't fire a spurious resume mid-interaction).
func (tc *TrackerClient) disarmRTC() {
	_ = osWriteFile(sysfsWakeAlarmPath, []byte("0"), 0644)
}

// runSleepLoop is the low-power mode for a DEDICATED e-ink dashboard. It cycles
// true suspend-to-RAM with an RTC wake, which the device validates as:
//
//	render -> (once) stop lab126_gui + unload the screensaver
//	  -> arm /sys/class/rtc/rtc0/wakealarm +interval
//	  -> disable Wi-Fi (releases the WLAN wakeup source; else EBUSY)
//	  -> echo mem > /sys/power/state   (blocks until the RTC fires)
//	  -> re-enable Wi-Fi, render again
//
// Crucially, preventScreenSaver=1 is kept asserted across the entire loop and
// re-asserted after waitForNetwork. It does not hold a kernel wakelock (so it
// never blocks /sys/power/state), and keeping it set prevents Amazon's powerd
// from running its own 10-minute inactivity timer and hijacking the device into
// native screensaver sleep + deep hibernation when transitioning to an awake
// phase (such as morning commute peak).
//
// The rendered e-ink image is bistable and stays visible through the suspend.
// `allowSuspend` gates the whole path for safe testing; without it we wait on
// the wall clock. Intervals below minSuspendInterval also stay awake.
func (tc *TrackerClient) runSleepLoop(ctx context.Context, cancel context.CancelFunc, allowSuspend bool) {
	prepared := false
	wakeLog := ""
	for {
		select {
		case <-ctx.Done():
			tc.cleanup()
			return
		default:
		}

		// Stay awake and ensure Wi-Fi is up to fetch/render. Re-assert
		// preventScreenSaver=1 after waitForNetwork as well, in case the
		// immediate post-resume LIPC call raced with powerd thawing.
		lipcSet("com.lab126.powerd", "preventScreenSaver", "1")
		tc.setWireless(true)
		if !tc.waitForNetwork(ctx) {
			tc.cleanup()
			return
		}
		lipcSet("com.lab126.powerd", "preventScreenSaver", "1")
		if wakeLog != "" {
			tc.logRemote(wakeLog)
			wakeLog = ""
		}
		serverPollSec := tc.fetchAndDrawDashboard(ctx, cancel)
		if ctx.Err() != nil {
			tc.cleanup()
			return
		}
		// Sleep mode follows the *schedule's* cadence, deliberately ignoring the
		// resident-mode "fast poll" hold. Otherwise an off-peak data tap held the
		// device awake for 10 minutes showing the idle face -- while the button
		// handlers were still live (deceptive). Off-peak we suspend; peak (60s)
		// keeps us awake and interactive.
		interval := time.Duration(serverPollSec) * time.Second
		if serverPollSec <= 0 {
			tc.mu.Lock()
			p, lastPoll, failures := tc.policy, tc.lastPollSec, tc.consecutiveFailures
			tc.mu.Unlock()
			interval = fallbackPollInterval(wallNowFn(), p, lastPoll, failures)
		}

		policy := tc.currentPolicy()
		now := wallNowFn()
		if !allowSuspend || !policy.Suspend || interval < minSuspendInterval {
			waitInterval := policy.clampToBoundary(now, alignDelay(now, interval))
			tc.logRemote(fmt.Sprintf("Sleep mode: staying awake for %s (allow=%v, suspend=%v).", waitInterval.Round(time.Second), allowSuspend, policy.Suspend))
			if !tc.waitOrInteract(ctx, cancel, waitInterval, policy) {
				tc.cleanup()
				return
			}
			continue
		}

		wakeInterval := policy.clampToBoundary(now, interval)
		if wakeInterval < minSuspendInterval {
			tc.logRemote(fmt.Sprintf("Sleep mode: boundary wake in %s (< minSuspendInterval); staying awake.", wakeInterval.Round(time.Second)))
			if !tc.waitOrInteract(ctx, cancel, wakeInterval, policy) {
				tc.cleanup()
				return
			}
			continue
		}
		if wakeInterval < interval {
			tc.logRemote(fmt.Sprintf("Sleep mode: clamped sleep interval %s -> %s (phase until %s).", interval.Round(time.Second), wakeInterval.Round(time.Second), policy.Until.Format("15:04")))
		}

		if !prepared {
			tc.prepareDisplayForSleep(ctx)
			prepared = true
			tc.logRemote("Sleep mode: framework stopped, screensaver unloaded.")
		}

		// Wait for any active diagnostics (notably probeRTCWake which mutates
		// /sys/class/rtc/rtc0/wakealarm) before arming the RTC and dropping Wi-Fi.
		if !tc.waitPendingDiagnostics(ctx) || ctx.Err() != nil {
			tc.cleanup()
			return
		}

		// Touch cannot wake this SoC (the Parade driver never arms its IRQ for
		// wake, and the touch rails are cut in suspend), so we do not arm it.
		// The power button is the wake source; pressing it starts an interaction
		// session (detected below via a still-armed RTC alarm).
		// Deliberately keep preventScreenSaver=1 asserted across direct kernel
		// suspend so powerd's userland idle/hibernation timer stays inhibited.
		if !tc.armSysfsWake(wakeInterval) {
			tc.logRemote("Sleep mode: could not arm RTC; wall-clock wait.")
			tc.setWireless(true)
			if !tc.waitOrInteract(ctx, cancel, wakeInterval, policy) {
				tc.cleanup()
				return
			}
			continue
		}

		tc.logRemote(fmt.Sprintf("Sleep mode: suspending for %s (rtc armed, face=%s).", wakeInterval.Round(time.Second), tc.getPresentation()))
		tc.flushLogs(ctx)
		tc.closeIdleConnections()
		tc.setWireless(false)
		if !sleepWithContext(ctx, suspendSettleDelay) {
			tc.disarmRTC()
			tc.setWireless(true)
			tc.cleanup()
			return
		}
		elapsed, err := tc.enterSuspend()
		tc.closeIdleConnections()
		tc.setWireless(true)
		if err != nil {
			tc.disarmRTC()
			tc.logRemote(fmt.Sprintf("Sleep mode: suspend failed (%v) after %s; wall-clock wait.", err, elapsed.Round(time.Second)))
			if !tc.waitOrInteract(ctx, cancel, wakeInterval, policy) {
				tc.cleanup()
				return
			}
			continue
		}

		// Wake reason: a fired RTC alarm clears itself, so a still-armed alarm
		// means a person woke us by pressing the power button, not the schedule.
		if tc.rtcAlarmStillArmed() {
			tc.disarmRTC()
			tc.drainPowerWake()
			tc.logRemote(fmt.Sprintf("Power-button wake after %s: starting interactive session.", elapsed.Round(time.Second)))
			if !tc.runInteractiveSession(ctx, cancel, policy) {
				tc.cleanup()
				return
			}
			continue
		}
		wakeLog = fmt.Sprintf("Sleep mode: woke after %s.", elapsed.Round(time.Second))
	}
}

func (tc *TrackerClient) isInteractiveFace() bool {
	return tc.getPresentation() == "interactive" || tc.inSession()
}

func (tc *TrackerClient) waitOrInteract(ctx context.Context, cancel context.CancelFunc, d time.Duration, policy Policy) bool {
	ok, powerWake := tc.sleepWallClockWake(ctx, d)
	if !ok {
		return false
	}
	if powerWake && !tc.isInteractiveFace() {
		return tc.runInteractiveSession(ctx, cancel, policy)
	}
	return true
}

func (tc *TrackerClient) runInteractiveSession(ctx context.Context, cancel context.CancelFunc, policy Policy) bool {
	sessionTimeout := policy.Session
	if interactionHoldDuration != 90*time.Second || sessionTimeout == 0 {
		sessionTimeout = interactionHoldDuration
	}
	return tc.interactionAwake(ctx, cancel, sessionTimeout)
}

func (tc *TrackerClient) drainPowerWake() {
	for {
		select {
		case <-tc.powerWakeCh:
		default:
			return
		}
	}
}

func sleepWithContext(ctx context.Context, d time.Duration) bool {
	if d <= 0 {
		return ctx.Err() == nil
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

var (
	networkWaitAttempts = 30
	networkWaitInterval = 500 * time.Millisecond
)

// waitForNetwork waits until the default route is reachable, so a fetch right
// after resume doesn't fail before Wi-Fi has re-associated. Bounded so it can't
// hang; the caller still proceeds and lets the fetch retry if it times out.
func (tc *TrackerClient) waitForNetwork(ctx context.Context) bool {
	for i := 0; i < networkWaitAttempts; i++ {
		if ctx.Err() != nil {
			return false
		}
		if checkNetworkFn(ctx) {
			return true
		}
		if !sleepWithContext(ctx, networkWaitInterval) {
			return false
		}
	}
	return ctx.Err() == nil
}

// checkNetworkFn reports whether the network looks usable. Seam for tests.
var checkNetworkFn = func(ctx context.Context) bool {
	cmd := execCommandContext(ctx, "ip", "route")
	out, err := cmd.Output()
	if err != nil {
		return false
	}
	return strings.Contains(string(out), "default")
}

// sleepWallClock waits `d`, interruptible by ctx or forced refresh taps. Returns false if ctx ended.
func (tc *TrackerClient) sleepWallClock(ctx context.Context, d time.Duration) bool {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	case <-tc.refreshCh:
		return true
	}
}

// sleepWallClockWake waits `d`, interruptible by ctx, forced refresh taps, or
// a power-key press on an idle/dormant screen.
func (tc *TrackerClient) sleepWallClockWake(ctx context.Context, d time.Duration) (ok bool, powerWake bool) {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false, false
	case <-timer.C:
		return true, false
	case <-tc.refreshCh:
		return true, false
	case <-tc.powerWakeCh:
		return true, true
	}
}

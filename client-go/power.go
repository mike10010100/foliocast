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
// Variables for tests.
var (
	suspendSettleDelay = 2 * time.Second
	suspendRetryLimit  = 2
	suspendRetryDelay  = 3 * time.Second
	spuriousWakeLimit  = 5
	wakeAnomalySlack   = 15 * time.Second
)

// Sysfs wakealarm, power-state, CPU, and interrupt nodes. On the PW5 (BD71828
// RTC) the kernel wakealarm is the reliable wake source; powerd's rtcWakeup is
// only writable inside its readyToSuspend window and adds a ~60s delay, so we
// drive the kernel directly.
var (
	sysfsWakeAlarmPath = "/sys/class/rtc/rtc0/wakealarm"
	powerStatePath     = "/sys/power/state"
	cpuFreqGlob        = "/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"
	cpuOnlineGlob      = "/sys/devices/system/cpu/cpu[1-9]*/online"
	procInterruptsPath = "/proc/interrupts"
)

// humanWakeIRQKeywords match /proc/interrupts labels for physical user wake
// inputs (power key and magnetic cover) while excluding charger/AC interrupts
// (e.g. bd71828-pwr-dcin-in) and kernel alarmtimer wakes.
var humanWakeIRQKeywords = []string{
	"pwr-shortpush",
	"pwr-midpush",
	"pwr-longpush",
	"gpio_keys",
	"gpio-keys",
	"pwrkey",
	"power_key",
	"onkey",
	"hall_sensor",
}

// restoreDynamicCPUGovernor switches any CPU scaling_governor currently pinned
// to "powersave" (e.g. inherited across an OTA syscall.Exec from v2.5.1-v2.5.3)
// back to "ondemand" so 60s peak fetch/render bursts race to idle cleanly.
// Cores already using a dynamic governor are left untouched.
func (tc *TrackerClient) restoreDynamicCPUGovernor() {
	paths, err := globInputs(cpuFreqGlob)
	if err != nil || len(paths) == 0 {
		return
	}
	for _, p := range paths {
		curBytes, err := osReadFile(p)
		if err != nil {
			continue
		}
		if strings.TrimSpace(string(curBytes)) == "powersave" {
			_ = osWriteFile(p, []byte("ondemand"), 0644)
		}
	}
}

// parsePowerButtonIRQCount sums per-CPU interrupt counts in /proc/interrupts
// for physical power-button and magnetic-cover wake IRQs. Returns (0, false)
// when no recognized power-button IRQ line is present so callers fail open on
// unfamiliar hardware.
func parsePowerButtonIRQCount(data []byte) (uint64, bool) {
	var total uint64
	matched := false
	for _, line := range strings.Split(string(data), "\n") {
		colon := strings.IndexByte(line, ':')
		if colon < 0 {
			continue
		}
		rest := line[colon+1:]
		lower := strings.ToLower(rest)
		isHumanIRQ := false
		for _, kw := range humanWakeIRQKeywords {
			if strings.Contains(lower, kw) {
				isHumanIRQ = true
				break
			}
		}
		if !isHumanIRQ {
			continue
		}
		matched = true
		for _, f := range strings.Fields(rest) {
			n, err := strconv.ParseUint(f, 10, 64)
			if err != nil {
				break
			}
			total += n
		}
	}
	return total, matched
}

func readPowerButtonIRQCount() (uint64, bool) {
	data, err := osReadFile(procInterruptsPath)
	if err != nil {
		return 0, false
	}
	return parsePowerButtonIRQCount(data)
}

// offlineSecondaryCPUs takes non-boot CPU cores (cpu1+) offline in dedicated
// dashboard mode to eliminate idle timer wakeups and core leakage. Records both
// newly offlined cores and cores already offlined across an OTA syscall.Exec so
// cleanup() always brings them back online cleanly.
func (tc *TrackerClient) offlineSecondaryCPUs() {
	paths, err := globInputs(cpuOnlineGlob)
	if err != nil || len(paths) == 0 {
		return
	}
	for _, p := range paths {
		curBytes, err := osReadFile(p)
		if err != nil {
			continue
		}
		cur := strings.TrimSpace(string(curBytes))
		if cur == "1" {
			if err := osWriteFile(p, []byte("0"), 0644); err != nil {
				continue
			}
		} else if cur != "0" {
			continue
		}
		tc.mu.Lock()
		tc.offlinedCPUs = append(tc.offlinedCPUs, p)
		tc.mu.Unlock()
	}
}

// restoreSecondaryCPUs brings back online any CPU cores offlined by offlineSecondaryCPUs.
func (tc *TrackerClient) restoreSecondaryCPUs() {
	tc.mu.Lock()
	saved := tc.offlinedCPUs
	tc.offlinedCPUs = nil
	tc.mu.Unlock()
	for _, p := range saved {
		_ = osWriteFile(p, []byte("1"), 0644)
	}
}

// disableBluetooth turns off Kindle's Bluetooth daemon radio via LIPC when no
// audio/BT peripheral is connected, leaving MediaTek WMT / Wi-Fi untouched.
func (tc *TrackerClient) disableBluetooth() {
	if strings.TrimSpace(lipcGet("com.lab126.btfd", "BTconnectedDevName")) != "" {
		return
	}
	state := strings.TrimSpace(lipcGet("com.lab126.btfd", "BTstate"))
	if state == "" || state == "0" {
		return
	}
	lipcSetStr("com.lab126.btfd", "BTenable", "0:1")
	tc.mu.Lock()
	tc.disabledBluetooth = true
	tc.mu.Unlock()
}

// restoreBluetooth re-enables Bluetooth if disableBluetooth turned it off.
func (tc *TrackerClient) restoreBluetooth() {
	tc.mu.Lock()
	wasDisabled := tc.disabledBluetooth
	tc.disabledBluetooth = false
	tc.mu.Unlock()
	if wasDisabled {
		lipcSetStr("com.lab126.btfd", "BTenable", "1:1")
	}
}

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
	tc.restoreDynamicCPUGovernor()
	tc.offlineSecondaryCPUs()
	tc.disableBluetooth()
	prepared := false
	needNetWake := true
	loggedAwakeKey := ""
	loggedSuspendKey := ""
	wakeLog := ""
	for {
		select {
		case <-ctx.Done():
			tc.cleanup()
			return
		default:
		}

		// Stay awake and ensure Wi-Fi is up to fetch/render. Skip redundant
		// lipc forks on consecutive awake ticks (e.g. 60s peak polling) when
		// Wi-Fi never went down; always re-assert preventScreenSaver=1 on
		// startup, post-resume, and route recovery.
		if needNetWake || !checkNetworkFn(ctx) {
			lipcSet("com.lab126.powerd", "preventScreenSaver", "1")
			tc.setWireless(true)
			if !tc.waitForNetwork(ctx) {
				tc.cleanup()
				return
			}
			lipcSet("com.lab126.powerd", "preventScreenSaver", "1")
			needNetWake = false
		}
		if wakeLog != "" {
			tc.logRemote(wakeLog)
			wakeLog = ""
		}
		serverPollSec := tc.fetchAndDrawDashboard(ctx, cancel)
		if ctx.Err() != nil {
			tc.cleanup()
			return
		}
		if serverPollSec <= 0 {
			needNetWake = true
		} else if !prepared {
			tc.prepareDisplayForSleep(ctx)
			prepared = true
			tc.logRemote("Sleep mode: framework stopped, screensaver unloaded.")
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
			loggedSuspendKey = ""
			awakeKey := fmt.Sprintf("%s|%v|%v", policy.Phase, allowSuspend, policy.Suspend)
			if awakeKey != loggedAwakeKey {
				tc.logRemote(fmt.Sprintf("Sleep mode: staying awake for %s (phase=%s, allow=%v, suspend=%v).", waitInterval.Round(time.Second), policy.Phase, allowSuspend, policy.Suspend))
				loggedAwakeKey = awakeKey
			}
			if !tc.waitOrInteract(ctx, cancel, waitInterval, policy) {
				tc.cleanup()
				return
			}
			continue
		}

		wakeInterval := policy.clampToBoundary(now, interval)
		if wakeInterval < minSuspendInterval {
			loggedSuspendKey = ""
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

		loggedAwakeKey = ""
		suspendKey := fmt.Sprintf("%s|%s|%d", policy.Phase, tc.getPresentation(), int(wakeInterval.Seconds()))
		if wakeInterval < interval || suspendKey != loggedSuspendKey {
			tc.logRemote(fmt.Sprintf("Sleep mode: suspending for %s (rtc armed, face=%s).", wakeInterval.Round(time.Second), tc.getPresentation()))
			loggedSuspendKey = suspendKey
		}
		tc.flushLogs(ctx)
		tc.closeIdleConnections()
		tc.setWireless(false)
		needNetWake = true
		if !sleepWithContext(ctx, suspendSettleDelay) {
			tc.disarmRTC()
			tc.setWireless(true)
			tc.cleanup()
			return
		}

		tc.drainPowerWake()
		prePowerIRQ, prePowerIRQOK := readPowerButtonIRQCount()
		totalElapsed := time.Duration(0)
		var err error
		retries := 0
		spuriousWakes := 0
		powerWakeDuringRetry := false
		humanWake := false
		for {
			var elapsed time.Duration
			elapsed, err = tc.enterSuspend()
			totalElapsed += elapsed
			isSpurious := false
			if err == nil {
				if !tc.rtcAlarmStillArmed() {
					break
				}
				postPowerIRQ, postPowerIRQOK := readPowerButtonIRQCount()
				if tc.consumePowerWake() || !prePowerIRQOK || !postPowerIRQOK || postPowerIRQ > prePowerIRQ {
					humanWake = true
					break
				}
				// Early resume with our RTC still armed and zero power-button IRQ delta
				// (e.g. Lab126's daily alarmtimer/AdmDaemon wake): stay dark with Wi-Fi
				// off and immediately re-suspend for the remaining interval.
				spuriousWakes++
				if spuriousWakes > spuriousWakeLimit || wakeInterval-totalElapsed < minSuspendInterval {
					tc.disarmRTC()
					break
				}
				isSpurious = true
			} else if retries >= suspendRetryLimit || elapsed >= 10*time.Second || wakeInterval-totalElapsed < minSuspendInterval {
				break
			}
			ok, pWake := tc.sleepRetryBackoff(ctx, suspendRetryDelay)
			if !ok {
				tc.disarmRTC()
				tc.setWireless(true)
				tc.cleanup()
				return
			}
			if pWake {
				powerWakeDuringRetry = true
				break
			}
			totalElapsed += suspendRetryDelay
			remaining := wakeInterval - totalElapsed
			if remaining < minSuspendInterval || !tc.armSysfsWake(remaining) {
				if isSpurious {
					tc.disarmRTC()
				}
				break
			}
			if isSpurious {
				prePowerIRQ, prePowerIRQOK = readPowerButtonIRQCount()
			} else {
				retries++
			}
		}

		tc.closeIdleConnections()
		tc.invalidateLightingCache()
		tc.requestFullRefresh()
		tc.setWireless(true)

		if powerWakeDuringRetry || humanWake {
			tc.disarmRTC()
			tc.drainPowerWake()
			if powerWakeDuringRetry {
				tc.logRemote(fmt.Sprintf("Power-button wake during suspend retry after %s: starting interactive session.", totalElapsed.Round(time.Second)))
			} else {
				tc.logRemote(fmt.Sprintf("Power-button wake after %s: starting interactive session.", totalElapsed.Round(time.Second)))
			}
			if !tc.runInteractiveSession(ctx, cancel, policy) {
				tc.cleanup()
				return
			}
			continue
		}
		if err != nil {
			tc.disarmRTC()
			tc.logRemote(fmt.Sprintf("Sleep mode: suspend failed (%v) after %s (%d retries); wall-clock wait.", err, totalElapsed.Round(time.Second), retries))
			remaining := wakeInterval - totalElapsed
			if remaining < time.Second {
				remaining = time.Second
			}
			if !tc.waitOrInteract(ctx, cancel, remaining, policy) {
				tc.cleanup()
				return
			}
			continue
		}

		drift := totalElapsed - wakeInterval
		if drift < 0 {
			drift = -drift
		}
		if retries > 0 || spuriousWakes > 0 || drift > wakeAnomalySlack {
			if spuriousWakes > 0 {
				wakeLog = fmt.Sprintf("Sleep mode: woke after %s (expected %s, retries=%d, spurious=%d).", totalElapsed.Round(time.Second), wakeInterval.Round(time.Second), retries, spuriousWakes)
			} else {
				wakeLog = fmt.Sprintf("Sleep mode: woke after %s (expected %s, retries=%d).", totalElapsed.Round(time.Second), wakeInterval.Round(time.Second), retries)
			}
		}
	}
}

func (tc *TrackerClient) sleepRetryBackoff(ctx context.Context, d time.Duration) (ok bool, powerWake bool) {
	if d <= 0 {
		return ctx.Err() == nil, false
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false, false
	case <-tc.powerWakeCh:
		return true, true
	case <-timer.C:
		return true, false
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

func (tc *TrackerClient) consumePowerWake() bool {
	select {
	case <-tc.powerWakeCh:
		return true
	default:
		return false
	}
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
	networkWaitAttempts = 100
	networkWaitInterval = 150 * time.Millisecond
	procNetRoutePath    = "/proc/net/route"
)

// hasDefaultRouteFromProcNetRoute parses Linux /proc/net/route contents and
// reports whether an UP (RTF_UP=0x1) default route (Destination 00000000) exists.
func hasDefaultRouteFromProcNetRoute(data []byte) bool {
	lines := strings.Split(string(data), "\n")
	for i := 1; i < len(lines); i++ {
		fields := strings.Fields(lines[i])
		if len(fields) < 4 || fields[1] != "00000000" {
			continue
		}
		flags, err := strconv.ParseUint(fields[3], 16, 32)
		if err == nil && (flags&0x1) != 0 {
			return true
		}
	}
	return false
}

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

// checkNetworkFn reports whether the network looks usable. Reads /proc/net/route
// directly (zero subprocess forks) and falls back to `ip route` if unavailable.
// Seam for tests.
var checkNetworkFn = func(ctx context.Context) bool {
	if data, err := osReadFile(procNetRoutePath); err == nil {
		return hasDefaultRouteFromProcNetRoute(data)
	}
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

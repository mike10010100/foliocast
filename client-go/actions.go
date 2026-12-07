// Package main implements the FolioCast v2 e-ink client.
package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"time"
)

var (
	osExit    = os.Exit
	exitDelay = 500 * time.Millisecond
)

// DeviceAction is a named, allowlisted maintenance action or hardware probe.
type DeviceAction struct {
	Fn      func(ctx context.Context) string
	Timeout time.Duration
}

var defaultActionTimeout = 60 * time.Second

// deviceActions contains strictly lifecycle actions allowed via X-FolioCast-Action.
var deviceActions = map[string]DeviceAction{
	"restart":      {Fn: actionRestart},
	"reboot":       {Fn: actionReboot},
	"update":       {Fn: actionUpdate},
	"clear_backup": {Fn: actionClearBackup},
}

// diagnosticProbes quarantines Kindle hardware probes under X-FolioCast-Diag: probe:<name>.
var diagnosticProbes = map[string]DeviceAction{
	"probe-frontlight": {Fn: probeFrontlight},
	"probe-touch":      {Fn: probeTouch},
	"probe-touch-raw":  {Fn: probeTouchRaw},
	"probe-rtc":        {Fn: probeRTC},
	"probe-lipc":       {Fn: probeLIPC},
	"disable-ads":      {Fn: actionDisableAds},
}

// runLifecycleAction handles actions with access to TrackerClient for self-reexec.
func (tc *TrackerClient) runLifecycleAction(ctx context.Context, name string) (string, bool) {
	if name == "restart" {
		tc.logRemote("Restart action received; re-execing client binary...")
		tc.flushLogs(ctx)
		rebuilt := buildReexecArgs(os.Args, tc.getServerURL(), tc.getViewMode(), tc.isManualViewActive())
		if err := sysExec(BinaryPath, rebuilt, os.Environ()); err == nil {
			return "re-execed client binary", true
		}
		// Fallback if BinaryPath is unavailable: restore framework UI before exit.
		tc.cleanup()
		return runAction(ctx, name)
	}
	if name == "update" {
		clearOTABackoffs()
		_ = osRemove(BackupPath)
		return "cleared OTA backoff and backup; checking for verified update", true
	}
	return runAction(ctx, name)
}

// runAction executes an allowlisted lifecycle action by name.
func runAction(ctx context.Context, name string) (string, bool) {
	act, ok := deviceActions[name]
	if !ok {
		return fmt.Sprintf("unknown action %q", name), false
	}
	return execDeviceAction(ctx, act), true
}

// runProbe executes an allowlisted diagnostic hardware probe by name.
func runProbe(ctx context.Context, name string) (string, bool) {
	probe, ok := diagnosticProbes[name]
	if !ok {
		return fmt.Sprintf("unknown probe %q", name), false
	}
	return execDeviceAction(ctx, probe), true
}

func execDeviceAction(ctx context.Context, act DeviceAction) string {
	timeout := act.Timeout
	if timeout == 0 {
		timeout = defaultActionTimeout
	}
	actx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	return act.Fn(actx)
}

func actionRestart(ctx context.Context) string {
	go func() {
		if exitDelay > 0 {
			time.Sleep(exitDelay)
		}
		osExit(0)
	}()
	return "restarting client binary..."
}

func actionReboot(ctx context.Context) string {
	return shell(ctx, "reboot 2>&1 || shutdown -r now 2>&1")
}

func actionUpdate(ctx context.Context) string {
	go func() {
		if exitDelay > 0 {
			time.Sleep(exitDelay)
		}
		osExit(0)
	}()
	return shell(ctx, "rm -f /tmp/foliocast-arm /mnt/us/documents/foliocast_backup 2>&1; echo update scheduled on restart")
}

func actionClearBackup(ctx context.Context) string {
	return shell(ctx, "rm -rf /mnt/us/documents/foliocast_backup /tmp/foliocast_backup* 2>&1; echo done")
}

func shell(ctx context.Context, script string) string {
	cmd := execCommandContext(ctx, "sh", "-c", script)
	out, err := cmd.CombinedOutput()
	s := strings.TrimSpace(string(out))
	if err != nil && s == "" {
		return fmt.Sprintf("<error: %v>", err)
	}
	if err != nil {
		return fmt.Sprintf("%s\n<exit: %v>", s, err)
	}
	return s
}

func probeFrontlight(ctx context.Context) string {
	return shell(ctx, "echo intensity=$(lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null); echo warmth=$(lipc-get-prop com.lab126.powerd schedAmberLevel 2>/dev/null)")
}

func probeTouch(ctx context.Context) string {
	return shell(ctx, "grep -E 'Name|Handlers' /proc/bus/input/devices 2>/dev/null")
}

func probeTouchRaw(ctx context.Context) string {
	return shell(ctx, "for d in /sys/class/input/event*; do echo \"$(basename $d): $(cat $d/device/name 2>/dev/null)\"; done")
}

func probeRTC(ctx context.Context) string {
	return shell(ctx, "echo wakealarm=$(cat /sys/class/rtc/rtc0/wakealarm 2>/dev/null); echo wake_lock=$(cat /sys/power/wake_lock 2>/dev/null)")
}

func probeLIPC(ctx context.Context) string {
	return shell(ctx, "ps -eo pid,user,comm 2>/dev/null | grep -iE 'lab126|powerd|blanket|framework|appmgrd'")
}

func actionDisableAds(ctx context.Context) string {
	var b strings.Builder
	db := "/var/local/appreg.db"
	sqlitePath := shell(ctx, "command -v sqlite3")
	if sqlitePath != "" && !strings.HasPrefix(sqlitePath, "<error:") && !strings.Contains(sqlitePath, "<exit:") {
		sql := `sqlite3 ` + db + ` "UPDATE properties SET value='false' WHERE name='adunit.viewable';" 2>&1`
		b.WriteString("sqlite3 update: " + shell(ctx, sql) + "\n")
	}
	b.WriteString("rm adunits: " + shell(ctx, "rm -rf /var/local/adunits /mnt/us/.assets 2>&1; echo done"))
	return strings.TrimSpace(b.String())
}

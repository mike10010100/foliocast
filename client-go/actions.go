// Package main implements the FolioCast v2 e-ink client.
package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"time"
	"unicode"
)

var (
	osExit         = os.Exit
	exitDelay      = 500 * time.Millisecond
	probeSysfsRoot = "" // Empty in production; tests may point at a TempDir jail.
)

const (
	maxProbeOutputBytes = 32 * 1024
	maxSysfsReadBytes   = 16 * 1024
	maxSysfsDirEntries  = 200
	maxProbePathLen     = 200
)

var (
	sysfsPathRe = regexp.MustCompile(`^/(?:[a-zA-Z0-9._+-]+/)*[a-zA-Z0-9._+-]+$`)
	lipcIdentRe = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$`)

	allowedProcFiles = map[string]bool{
		"/proc/uptime":     true,
		"/proc/loadavg":    true,
		"/proc/meminfo":    true,
		"/proc/stat":       true,
		"/proc/interrupts": true,
		"/proc/cpuinfo":    true,
		"/proc/version":    true,
		"/proc/cmdline":    true,
		"/proc/mounts":     true,
		"/proc/modules":    true,
		"/proc/devices":    true,
		"/proc/wakelocks":  true,
		"/proc/timer_list": true,
	}
	allowedProcDirs = []string{
		"/proc/net",
		"/proc/bus/input",
		"/proc/sys/vm",
		"/proc/sys/net",
	}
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
	"probe-power":      {Fn: probePower},
	"probe-net":        {Fn: probeNet},
	"probe-procs":      {Fn: probeProcs},
	"probe-display":    {Fn: probeDisplay},
	"disable-ads":      {Fn: actionDisableAds},
}

// runLifecycleAction handles actions with access to TrackerClient for self-reexec.
func (tc *TrackerClient) runLifecycleAction(ctx context.Context, name string) (string, bool) {
	if name == "restart" {
		tc.logRemote("Restart action received; re-execing client binary...")
		tc.flushLogs(ctx)
		tc.stopPowerListener()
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

// runProbe executes an allowlisted diagnostic hardware probe or a jailed,
// strictly read-only parameterized probe (sysfs:<path>, lipc-get:<target>:<prop>).
func runProbe(ctx context.Context, name string) (string, bool) {
	if strings.HasPrefix(name, "sysfs:") {
		rawPath := strings.TrimPrefix(name, "sysfs:")
		res, ok := probeSysfs(rawPath)
		return truncateProbeOutput(res), ok
	}
	if strings.HasPrefix(name, "lipc-get:") {
		spec := strings.TrimPrefix(name, "lipc-get:")
		res, ok := probeLipcGet(ctx, spec)
		return truncateProbeOutput(res), ok
	}
	probe, ok := diagnosticProbes[name]
	if !ok {
		return fmt.Sprintf("unknown probe %q", name), false
	}
	return truncateProbeOutput(execDeviceAction(ctx, probe)), true
}

func truncateProbeOutput(s string) string {
	if len(s) <= maxProbeOutputBytes {
		return s
	}
	return s[:maxProbeOutputBytes] + "\n...[truncated]"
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

func probePower(ctx context.Context) string {
	return shell(ctx, `echo "=== power_supply ==="; ls -la /sys/class/power_supply 2>/dev/null; for d in /sys/class/power_supply/*; do [ -e "$d" ] || continue; echo "--- $d ---"; ls "$d" 2>/dev/null | tr '\n' ' '; echo ""; for f in type status capacity online present current_now current_avg voltage_now charge_now charge_full temp uevent; do [ -r "$d/$f" ] && echo "  $f=$(head -c 512 "$d/$f" 2>/dev/null | tr '\n' ' ')"; done; done; echo "=== /sys/power ==="; for f in state mem_sleep wakeup_count wake_lock; do [ -r "/sys/power/$f" ] && echo "  $f=$(cat "/sys/power/$f" 2>/dev/null)"; done; echo "=== cpufreq ==="; for d in /sys/devices/system/cpu/cpu*/cpufreq; do [ -d "$d" ] || continue; echo "--- $d ---"; for f in scaling_governor scaling_available_governors scaling_cur_freq scaling_min_freq scaling_max_freq; do [ -r "$d/$f" ] && echo "  $f=$(cat "$d/$f" 2>/dev/null)"; done; done; if [ -r /sys/kernel/debug/wakeup_sources ]; then echo "=== active wakeup_sources ==="; awk 'NR==1 || $6+0 > 0' /sys/kernel/debug/wakeup_sources 2>/dev/null | head -n 40; fi`)
}

func probeNet(ctx context.Context) string {
	return shell(ctx, `echo "=== iwconfig ==="; iwconfig 2>/dev/null | sed 's/ESSID:"[^"]*"/ESSID:"<redacted>"/g; s/Access Point: [0-9A-Fa-f:]*/Access Point: <redacted>/g' || echo "<none>"; echo "=== iw power_save ==="; iw dev 2>/dev/null | grep -viE 'ssid|addr'; iw dev wlan0 get power_save 2>/dev/null || true; echo "=== /proc/net/wireless ==="; cat /proc/net/wireless 2>/dev/null || echo "<missing>"; echo "=== /proc/net/route ==="; cat /proc/net/route 2>/dev/null || echo "<missing>"; echo "=== wpa_cli ==="; wpa_cli status 2>/dev/null | grep -iE 'wpa_state|freq|mode|key_mgmt' || true; echo "=== wifid lipc ==="; for p in cmState signalStrength; do echo "  $p=$(lipc-get-prop com.lab126.wifid "$p" 2>/dev/null)"; done; echo "=== bluetooth ==="; ls -la /sys/class/bluetooth 2>/dev/null || echo "<none>"; rfkill list 2>/dev/null || true; hciconfig 2>/dev/null || true; lipc-probe -a 2>/dev/null | grep -iE 'bt|blue' || true; lipc-probe -v com.lab126.btfd 2>/dev/null | head -n 20 || true; for p in BTState state radioState powerState enabled; do v=$(lipc-get-prop com.lab126.btfd "$p" 2>/dev/null); [ -n "$v" ] && echo "  btfd.$p=$v"; done`)
}

func probeProcs(ctx context.Context) string {
	return shell(ctx, `echo "=== loadavg ==="; cat /proc/loadavg 2>/dev/null; echo "=== meminfo ==="; head -n 12 /proc/meminfo 2>/dev/null; echo "=== userspace processes ==="; (ps -eo pid,ppid,user,stat,pcpu,rss,comm 2>/dev/null | awk 'NR==1 || ($2 != 2 && $1 != 2)' || ps aux 2>/dev/null || ps) | head -n 120; echo "=== interrupts ==="; head -n 40 /proc/interrupts 2>/dev/null; echo "=== dmesg tail ==="; dmesg 2>/dev/null | tail -n 50`)
}

func probeDisplay(ctx context.Context) string {
	return shell(ctx, `echo "=== fb0 ==="; ls /sys/class/graphics/fb0 2>/dev/null | tr '\n' ' '; echo ""; for f in name modes mode virtual_size bits_per_pixel rotate blank; do [ -r "/sys/class/graphics/fb0/$f" ] && echo "  $f=$(cat "/sys/class/graphics/fb0/$f" 2>/dev/null | tr '\n' ' ')"; done; echo "=== epdc ==="; ls -d /sys/devices/platform/*epdc* /sys/module/*epdc* /sys/class/misc/*epdc* 2>/dev/null || echo "<none>"; echo "=== eips usage ==="; eips -h 2>&1 | head -n 25`)
}

// isAllowedProbePath checks that a cleaned POSIX path lies strictly inside
// /sys or the safe read-only /proc allowlist.
func isAllowedProbePath(clean string) bool {
	if clean == "/sys" || strings.HasPrefix(clean, "/sys/") {
		return true
	}
	if allowedProcFiles[clean] {
		return true
	}
	for _, dir := range allowedProcDirs {
		if clean == dir || strings.HasPrefix(clean, dir+"/") {
			return true
		}
	}
	return false
}

// probeSysfs performs a strictly read-only, non-shell directory listing or file
// read jailed to /sys and the safe /proc allowlist, enforcing symlink checks.
func probeSysfs(rawPath string) (string, bool) {
	p := strings.TrimRight(strings.TrimSpace(rawPath), "/")
	if p == "" || len(p) > maxProbePathLen || !sysfsPathRe.MatchString(p) {
		return fmt.Sprintf("invalid sysfs/proc path %q", rawPath), false
	}
	for _, seg := range strings.Split(p, "/") {
		if seg == ".." || seg == "." {
			return fmt.Sprintf("path traversal rejected in %q", rawPath), false
		}
	}
	clean := path.Clean(p)
	if !isAllowedProbePath(clean) {
		return fmt.Sprintf("path %q outside allowed /sys and /proc diagnostic jail", clean), false
	}

	fsPath := clean
	if probeSysfsRoot != "" {
		fsPath = filepath.Join(probeSysfsRoot, filepath.FromSlash(clean))
	}
	resolvedFS, err := filepath.EvalSymlinks(fsPath)
	if err != nil {
		return fmt.Sprintf("<error: %v>", err), true
	}

	var resolvedLogical string
	if probeSysfsRoot == "" {
		resolvedLogical = path.Clean(filepath.ToSlash(resolvedFS))
	} else {
		resolvedRoot, rerr := filepath.EvalSymlinks(probeSysfsRoot)
		if rerr != nil {
			return fmt.Sprintf("<error: %v>", rerr), true
		}
		rel, rerr := filepath.Rel(resolvedRoot, resolvedFS)
		if rerr != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
			return fmt.Sprintf("symlink %q escapes allowed diagnostic jail", clean), false
		}
		resolvedLogical = path.Clean("/" + filepath.ToSlash(rel))
	}
	if !isAllowedProbePath(resolvedLogical) {
		return fmt.Sprintf("symlink %q -> %q escapes allowed diagnostic jail", clean, resolvedLogical), false
	}

	info, err := os.Stat(resolvedFS)
	if err != nil {
		return fmt.Sprintf("<error: %v>", err), true
	}
	if info.IsDir() {
		entries, err := os.ReadDir(resolvedFS)
		if err != nil {
			return fmt.Sprintf("<error: %v>", err), true
		}
		var b strings.Builder
		limit := len(entries)
		if limit > maxSysfsDirEntries {
			limit = maxSysfsDirEntries
		}
		for i := 0; i < limit; i++ {
			e := entries[i]
			suffix := ""
			if e.Type()&os.ModeSymlink != 0 {
				suffix = "@"
			} else if e.IsDir() {
				suffix = "/"
			}
			b.WriteString(e.Name())
			b.WriteString(suffix)
			b.WriteByte('\n')
		}
		if len(entries) > maxSysfsDirEntries {
			fmt.Fprintf(&b, "...[%d more entries]\n", len(entries)-maxSysfsDirEntries)
		}
		return strings.TrimRight(b.String(), "\n"), true
	}
	if !info.Mode().IsRegular() {
		return fmt.Sprintf("<rejected: %s is not a regular file or directory>", clean), true
	}

	f, err := os.Open(resolvedFS)
	if err != nil {
		return fmt.Sprintf("<error: %v>", err), true
	}
	defer f.Close()
	raw, err := io.ReadAll(io.LimitReader(f, maxSysfsReadBytes+1))
	if err != nil {
		return fmt.Sprintf("<error: %v>", err), true
	}
	truncated := len(raw) > maxSysfsReadBytes
	if truncated {
		raw = raw[:maxSysfsReadBytes]
	}
	var out strings.Builder
	for _, r := range string(raw) {
		if r == '\n' || r == '\t' || unicode.IsPrint(r) {
			out.WriteRune(r)
		} else {
			out.WriteByte(' ')
		}
	}
	res := strings.TrimSpace(out.String())
	if truncated {
		res += "\n...[truncated]"
	}
	if res == "" {
		return "<empty>", true
	}
	return res, true
}

// probeLipcGet queries a single read-only LIPC property directly via
// lipc-get-prop without invoking a shell.
func probeLipcGet(ctx context.Context, spec string) (string, bool) {
	parts := strings.Split(spec, ":")
	if len(parts) != 2 || !lipcIdentRe.MatchString(parts[0]) || !lipcIdentRe.MatchString(parts[1]) {
		return fmt.Sprintf("invalid lipc-get spec %q (want <target>:<prop>)", spec), false
	}
	pctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	cmd := execCommandContext(pctx, "lipc-get-prop", parts[0], parts[1])
	out, err := cmd.CombinedOutput()
	s := strings.TrimSpace(string(out))
	if err != nil && s == "" {
		return fmt.Sprintf("<error: %v>", err), true
	}
	if err != nil {
		return fmt.Sprintf("%s\n<exit: %v>", s, err), true
	}
	if s == "" {
		return "<empty>", true
	}
	return s, true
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

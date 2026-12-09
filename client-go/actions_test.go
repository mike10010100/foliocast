package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestShell_EdgeCases(t *testing.T) {
	orig := execCommandContext
	defer func() { execCommandContext = orig }()

	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.Command("echo", "hello world")
	}
	if res := shell(context.Background(), "test"); res != "hello world" {
		t.Fatalf("expected 'hello world', got %q", res)
	}

	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.Command("sh", "-c", "exit 1")
	}
	if res := shell(context.Background(), "test"); !strings.HasPrefix(res, "<error:") {
		t.Fatalf("expected error prefix, got %q", res)
	}

	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.Command("sh", "-c", "echo failed; exit 2")
	}
	if res := shell(context.Background(), "test"); !strings.Contains(res, "failed") || !strings.Contains(res, "<exit:") {
		t.Fatalf("expected exit format, got %q", res)
	}
}

func TestRunActionAndProbe_Allowlists(t *testing.T) {
	orig := execCommandContext
	defer func() { execCommandContext = orig }()
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.Command("echo", "ok")
	}

	if msg, ok := runAction(context.Background(), "nonexistent"); ok || !strings.Contains(msg, "unknown action") {
		t.Fatalf("expected unknown action failure, got %v, %q", ok, msg)
	}
	if msg, ok := runAction(context.Background(), "disable-ads"); ok {
		t.Fatalf("hardware probe must not run via runAction, got %v, %q", ok, msg)
	}
	if msg, ok := runProbe(context.Background(), "nonexistent"); ok || !strings.Contains(msg, "unknown probe") {
		t.Fatalf("expected unknown probe failure, got %v, %q", ok, msg)
	}

	for _, name := range []string{
		"probe-frontlight", "probe-touch", "probe-touch-raw", "probe-rtc", "probe-lipc",
		"probe-power", "probe-net", "probe-procs", "probe-display", "disable-ads",
	} {
		res, ok := runProbe(context.Background(), name)
		if !ok || res == "" {
			t.Errorf("runProbe(%q) = (%q, %v), want non-empty ok", name, res, ok)
		}
	}
}

func TestActionDisableAds(t *testing.T) {
	orig := execCommandContext
	defer func() { execCommandContext = orig }()
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		script := ""
		if len(arg) >= 2 {
			script = arg[1]
		}
		if strings.Contains(script, "command -v sqlite3") {
			return exec.Command("echo", "/usr/bin/sqlite3")
		}
		if strings.Contains(script, "UPDATE properties") {
			return exec.Command("echo", "updated")
		}
		return exec.Command("echo", "done")
	}

	res := actionDisableAds(context.Background())
	if !strings.Contains(res, "sqlite3 update:") || !strings.Contains(res, "rm adunits:") {
		t.Fatalf("unexpected actionDisableAds output: %s", res)
	}
}

func TestActionRestartRebootUpdateClearBackup(t *testing.T) {
	origExit := osExit
	origCmd := execCommandContext
	origDelay := exitDelay
	origExec := sysExec
	exitDelay = 0
	defer func() {
		exitDelay = origDelay
		osExit = origExit
		execCommandContext = origCmd
		sysExec = origExec
	}()

	exitCh := make(chan int, 2)
	osExit = func(code int) { exitCh <- code }
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.Command("echo", "mocked")
	}

	// Lifecycle restart prefers sysExec self-reexec
	reexeced := false
	sysExec = func(argv0 string, argv []string, envv []string) error {
		reexeced = true
		return nil
	}
	tc := NewTrackerClient("http://localhost:8000", "auto")
	if res, ok := tc.runLifecycleAction(context.Background(), "restart"); !ok || !reexeced || !strings.Contains(res, "re-execed") {
		t.Fatalf("expected self-reexec on restart, got (%q, %v, reexeced=%v)", res, ok, reexeced)
	}

	// Direct runAction restart fallback exits cleanly
	res, ok := runAction(context.Background(), "restart")
	if !ok || !strings.Contains(res, "restarting client binary") {
		t.Fatalf("unexpected restart result: %s", res)
	}
	select {
	case code := <-exitCh:
		if code != 0 {
			t.Errorf("expected exit code 0, got %d", code)
		}
	case <-time.After(time.Second):
		t.Error("timed out waiting for restart exit")
	}

	if res, ok := runAction(context.Background(), "reboot"); !ok || res != "mocked" {
		t.Fatalf("unexpected reboot result: %s", res)
	}
	if res, ok := runAction(context.Background(), "update"); !ok || res != "mocked" {
		t.Fatalf("unexpected update result: %s", res)
	}
	select {
	case code := <-exitCh:
		if code != 0 {
			t.Errorf("expected exit code 0, got %d", code)
		}
	case <-time.After(time.Second):
		t.Error("timed out waiting for update exit")
	}
	if res, ok := runAction(context.Background(), "clear_backup"); !ok || res != "mocked" {
		t.Fatalf("unexpected clear_backup result: %s", res)
	}

	// Lifecycle update clears OTA backoff without killing lab126_gui
	recordOTAFailure("deadbeef")
	if !isOTABackoff("deadbeef") {
		t.Fatal("expected OTA backoff set")
	}
	if res, ok := tc.runLifecycleAction(context.Background(), "update"); !ok || !strings.Contains(res, "cleared OTA backoff") {
		t.Fatalf("unexpected lifecycle update result: (%q, %v)", res, ok)
	}
	if isOTABackoff("deadbeef") {
		t.Error("expected lifecycle update to clear OTA backoffs")
	}
}

func TestActionDisableAds_MissingSqlite3(t *testing.T) {
	orig := execCommandContext
	defer func() { execCommandContext = orig }()
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		script := ""
		if len(arg) >= 2 {
			script = arg[1]
		}
		if strings.Contains(script, "command -v sqlite3") {
			return exec.Command("sh", "-c", "exit 1")
		}
		return exec.Command("echo", "done")
	}
	res := actionDisableAds(context.Background())
	if strings.Contains(res, "sqlite3 update:") {
		t.Fatalf("must not run sqlite3 update when sqlite3 is missing: %s", res)
	}
	if !strings.Contains(res, "rm adunits:") {
		t.Fatalf("expected adunits cleanup, got: %s", res)
	}
}

func TestRunProbe_SysfsJailAndLipcGet(t *testing.T) {
	root := t.TempDir()
	origRoot := probeSysfsRoot
	probeSysfsRoot = root
	defer func() { probeSysfsRoot = origRoot }()

	// Populate a realistic mini /sys, /proc, and forbidden /etc tree inside root.
	psDir := filepath.Join(root, "sys", "class", "power_supply", "bd71828")
	if err := os.MkdirAll(psDir, 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(psDir, "capacity"), []byte("74\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(psDir, "empty"), []byte(""), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(psDir, "big"), []byte(strings.Repeat("A", maxSysfsReadBytes+50)+"\x00"), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, "proc", "net"), 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "proc", "net", "wireless"), []byte("wlan0: 0000 70.\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "proc", "uptime"), []byte("12345.67 890.12\n"), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, "etc"), 0755); err != nil {
		t.Fatal(err)
	}
	secretFile := filepath.Join(root, "etc", "shadow")
	if err := os.WriteFile(secretFile, []byte("secret"), 0600); err != nil {
		t.Fatal(err)
	}
	// Symlink inside /sys pointing outside /sys into /etc/shadow (must be blocked).
	if err := os.Symlink(secretFile, filepath.Join(psDir, "escape_etc")); err != nil {
		t.Fatal(err)
	}
	// Symlink pointing outside root entirely (must be blocked).
	if err := os.Symlink("/etc/passwd", filepath.Join(psDir, "escape_host")); err != nil {
		t.Fatal(err)
	}
	// Valid symlink staying inside /sys (must be allowed).
	if err := os.Symlink(filepath.Join(psDir, "capacity"), filepath.Join(psDir, "cap_link")); err != nil {
		t.Fatal(err)
	}
	// FIFO inside /sys (must be rejected without blocking).
	fifoPath := filepath.Join(psDir, "pipe")
	if err := syscall.Mkfifo(fifoPath, 0644); err != nil {
		t.Fatal(err)
	}

	// 1. Allowed directory listing & regular file reads
	res, ok := runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828")
	if !ok || !strings.Contains(res, "capacity") || !strings.Contains(res, "cap_link@") {
		t.Fatalf("sysfs dir listing unexpected: ok=%v res=%q", ok, res)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/capacity")
	if !ok || res != "74" {
		t.Fatalf("sysfs capacity = (%q, %v), want ('74', true)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/cap_link")
	if !ok || res != "74" {
		t.Fatalf("sysfs internal symlink = (%q, %v), want ('74', true)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/empty")
	if !ok || res != "<empty>" {
		t.Fatalf("sysfs empty = (%q, %v), want ('<empty>', true)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/big")
	if !ok || !strings.HasSuffix(res, "...[truncated]") {
		t.Fatalf("sysfs big should truncate cleanly: ok=%v len=%d", ok, len(res))
	}
	res, ok = runProbe(context.Background(), "sysfs:/proc/net/wireless")
	if !ok || !strings.Contains(res, "wlan0") {
		t.Fatalf("proc/net/wireless = (%q, %v)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/proc/uptime")
	if !ok || !strings.Contains(res, "12345.67") {
		t.Fatalf("proc/uptime = (%q, %v)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/missing")
	if !ok || !strings.HasPrefix(res, "<error:") {
		t.Fatalf("sysfs missing should return error text: (%q, %v)", res, ok)
	}
	res, ok = runProbe(context.Background(), "sysfs:/sys/class/power_supply/bd71828/pipe")
	if !ok || !strings.Contains(res, "not a regular file") {
		t.Fatalf("sysfs fifo should be rejected non-blockingly: (%q, %v)", res, ok)
	}

	// 2. Jail escapes and invalid paths MUST return ok=false
	for _, bad := range []string{
		"sysfs:",
		"sysfs:/etc/shadow",
		"sysfs:/proc/1/environ",
		"sysfs:/sys/../etc/shadow",
		"sysfs:/sys/./class",
		"sysfs:/sys/class/power_supply/bd71828/escape_etc",
		"sysfs:/sys/class/power_supply/bd71828/escape_host",
		"sysfs:/sys/class;id",
	} {
		if r, ok := runProbe(context.Background(), bad); ok {
			t.Errorf("runProbe(%q) unexpectedly succeeded: %q", bad, r)
		}
	}

	// 3. lipc-get direct execution & validation
	origCtx := execCommandContext
	defer func() { execCommandContext = origCtx }()
	var gotName string
	var gotArgs []string
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		gotName = name
		gotArgs = append([]string(nil), arg...)
		return origCtx(ctx, "echo", "8")
	}
	res, ok = runProbe(context.Background(), "lipc-get:com.lab126.powerd:flIntensity")
	if !ok || res != "8" || gotName != "lipc-get-prop" || len(gotArgs) != 2 || gotArgs[0] != "com.lab126.powerd" || gotArgs[1] != "flIntensity" {
		t.Fatalf("lipc-get unexpected: res=%q ok=%v cmd=%s args=%v", res, ok, gotName, gotArgs)
	}
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	if r, ok := runProbe(context.Background(), "lipc-get:com.lab126.powerd:emptyProp"); !ok || r != "<empty>" {
		t.Fatalf("lipc-get empty = (%q, %v), want ('<empty>', true)", r, ok)
	}
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "sh", "-c", "echo fail; exit 1")
	}
	if r, ok := runProbe(context.Background(), "lipc-get:com.lab126.powerd:errProp"); !ok || !strings.Contains(r, "<exit:") {
		t.Fatalf("lipc-get error = (%q, %v)", r, ok)
	}
	for _, bad := range []string{
		"lipc-get:",
		"lipc-get:onlyone",
		"lipc-get:a:b:c",
		"lipc-get:-flag:prop",
		"lipc-get:com.lab126.powerd:-v",
		"lipc-get:com.lab126.powerd:foo;id",
	} {
		if r, ok := runProbe(context.Background(), bad); ok {
			t.Errorf("runProbe(%q) unexpectedly succeeded: %q", bad, r)
		}
	}

	// 4. truncateProbeOutput caps oversized output
	if got := truncateProbeOutput(strings.Repeat("X", maxProbeOutputBytes+100)); !strings.HasSuffix(got, "...[truncated]") {
		t.Errorf("expected truncateProbeOutput truncation suffix, len=%d", len(got))
	}
}

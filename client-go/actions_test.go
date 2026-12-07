package main

import (
	"context"
	"os/exec"
	"strings"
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

	for _, name := range []string{"probe-frontlight", "probe-touch", "probe-touch-raw", "probe-rtc", "probe-lipc", "disable-ads"} {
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

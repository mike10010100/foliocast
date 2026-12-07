package main

import (
	"context"
	"os"
	"strings"
	"time"
)

// DefaultCandidateServers lists fallback server addresses probed in sequence.
var DefaultCandidateServers = []string{
	"http://192.168.86.193:8000",
	"http://192.168.1.100:8000",
}

// ResolveServerURL determines the target host server URL in order of priority:
// 1. Command-line argument (-server <url> or -server=<url>)
// 2. Environment variable (FOLIOCAST_SERVER)
// 3. Configuration file (/mnt/us/documents/foliocast_server.txt, /tmp/foliocast_server.txt)
// 4. LAN Auto-discovery (UDP broadcast & Subnet sweep)
// 5. Default candidate servers probe
func ResolveServerURL(
	args []string,
	getenv func(string) string,
	readFile func(string) ([]byte, error),
) string {
	return ResolveServerURLWithDiscoverer(args, getenv, readFile, nil)
}

func normalizeServerURL(raw string) string {
	val := strings.TrimSpace(raw)
	if val == "" {
		return ""
	}
	if !strings.HasPrefix(val, "http://") && !strings.HasPrefix(val, "https://") {
		val = "http://" + val
	}
	return strings.TrimRight(val, "/")
}

// ResolveServerURLWithDiscoverer allows dependency injection of auto-discovery for testing.
func ResolveServerURLWithDiscoverer(
	args []string,
	getenv func(string) string,
	readFile func(string) ([]byte, error),
	discoverer func() (string, error),
) string {
	for i, arg := range args {
		if (arg == "-server" || arg == "--server") && i+1 < len(args) {
			if val := normalizeServerURL(args[i+1]); val != "" {
				return val
			}
		}
		if strings.HasPrefix(arg, "-server=") || strings.HasPrefix(arg, "--server=") {
			parts := strings.SplitN(arg, "=", 2)
			if val := normalizeServerURL(parts[1]); val != "" {
				return val
			}
		}
	}

	if getenv != nil {
		if val := normalizeServerURL(getenv("FOLIOCAST_SERVER")); val != "" {
			return val
		}
	}

	if readFile != nil {
		for _, p := range []string{ServerConfigFile, FallbackConfigFile} {
			if data, err := readFile(p); err == nil {
				if val := normalizeServerURL(string(data)); val != "" {
					return val
				}
			}
		}
	}

	if discoverer != nil {
		if discovered, err := discoverer(); err == nil && discovered != "" {
			return discovered
		}
	}

	for _, candidate := range DefaultCandidateServers {
		ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
		ok := verifyServerFn(ctx, candidate, 400*time.Millisecond)
		cancel()
		if ok {
			return candidate
		}
	}

	return DefaultCandidateServers[0]
}

// GetServerURL resolves server URL using production environment and auto-discovery.
func GetServerURL() string {
	return ResolveServerURLWithDiscoverer(
		os.Args,
		os.Getenv,
		os.ReadFile,
		func() (string, error) {
			ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
			defer cancel()
			return autoDiscover(ctx)
		},
	)
}

// RunMode selects the client's lifecycle loop.
type RunMode int

const (
	// ModeResident stays alive and polls on a timer.
	ModeResident RunMode = iota
	// ModeOneshot renders once and exits without clearing the screen.
	ModeOneshot
	// ModeSleep follows schedule intervals on the wall clock without kernel suspend.
	ModeSleep
	// ModeSleepSuspend cycles direct suspend-to-RAM with RTC wake between intervals.
	ModeSleepSuspend
)

var currentRunMode = ModeResident

func currentModeName() string {
	return currentRunMode.String()
}

// String renders the canonical FolioCast v2 run-mode name.
func (m RunMode) String() string {
	switch m {
	case ModeOneshot:
		return "oneshot"
	case ModeSleep:
		return "sleep"
	case ModeSleepSuspend:
		return "sleep-suspend"
	default:
		return "resident"
	}
}

// modeFlags maps a server-requested mode name to CLI flags. Returns nil for unknown modes.
func modeFlags(name string) []string {
	switch strings.ToLower(strings.TrimSpace(name)) {
	case "resident":
		return []string{"-resident"}
	case "oneshot":
		return []string{"-oneshot"}
	case "sleep":
		return []string{"-sleep"}
	case "sleep-suspend":
		return []string{"-sleep-suspend"}
	default:
		return nil
	}
}

// ResolveRunMode parses the run mode from CLI flags.
// -oneshot wins if combined; -sleep-suspend or (-sleep + -suspend) yields ModeSleepSuspend.
func ResolveRunMode(args []string) RunMode {
	mode := ModeResident
	suspend := false
	for _, arg := range args {
		switch strings.ToLower(strings.TrimSpace(arg)) {
		case "-oneshot", "--oneshot":
			return ModeOneshot
		case "-sleep-suspend", "--sleep-suspend":
			mode = ModeSleepSuspend
		case "-sleep", "--sleep":
			if mode != ModeSleepSuspend {
				mode = ModeSleep
			}
		case "-suspend", "--suspend":
			suspend = true
		case "-resident", "--resident":
			mode = ModeResident
		}
	}
	if mode == ModeSleep && suspend {
		return ModeSleepSuspend
	}
	return mode
}

// ResolveViewMode parses the initial view mode from command-line arguments.
func ResolveViewMode(args []string) string {
	for i, arg := range args {
		if (arg == "-view" || arg == "--view") && i+1 < len(args) {
			val := strings.ToLower(strings.TrimSpace(args[i+1]))
			if val == "auto" || policyViewRe.MatchString(val) {
				return val
			}
		}
		if strings.HasPrefix(arg, "-view=") || strings.HasPrefix(arg, "--view=") {
			parts := strings.SplitN(arg, "=", 2)
			val := strings.ToLower(strings.TrimSpace(parts[1]))
			if val == "auto" || policyViewRe.MatchString(val) {
				return val
			}
		}
	}
	return "auto"
}

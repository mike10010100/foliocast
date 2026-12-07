package main

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
)

func TestResolveServerURL(t *testing.T) {
	tests := []struct {
		name     string
		args     []string
		getenv   func(string) string
		readFile func(string) ([]byte, error)
		want     string
	}{
		{
			name: "CLI flag with trailing slash trimmed",
			args: []string{"/tmp/foliocast-arm", "-server", "http://10.0.0.5:8000/"},
			want: "http://10.0.0.5:8000",
		},
		{
			name: "CLI flag with space",
			args: []string{"/tmp/foliocast-arm", "-server", "http://10.0.0.5:8000"},
			want: "http://10.0.0.5:8000",
		},
		{
			name: "CLI flag with equals",
			args: []string{"/tmp/foliocast-arm", "-server=http://10.0.0.6:8000"},
			want: "http://10.0.0.6:8000",
		},
		{
			name: "CLI double-dash flag without scheme",
			args: []string{"/tmp/foliocast-arm", "--server", "10.0.0.7:8000"},
			want: "http://10.0.0.7:8000",
		},
		{
			name: "Environment variable priority over file",
			args: []string{"/tmp/foliocast-arm"},
			getenv: func(k string) string {
				if k == "FOLIOCAST_SERVER" {
					return "http://env-server:8000"
				}
				return ""
			},
			readFile: func(path string) ([]byte, error) {
				return []byte("http://file-server:8000"), nil
			},
			want: "http://env-server:8000",
		},
		{
			name:   "File fallback when no CLI or ENV",
			args:   []string{"/tmp/foliocast-arm"},
			getenv: func(k string) string { return "" },
			readFile: func(path string) ([]byte, error) {
				if path == ServerConfigFile {
					return []byte("http://kindle-file:8000\n"), nil
				}
				return nil, errors.New("not found")
			},
			want: "http://kindle-file:8000",
		},
		{
			name:   "Default fallback",
			args:   []string{"/tmp/foliocast-arm"},
			getenv: func(k string) string { return "" },
			readFile: func(path string) ([]byte, error) {
				return nil, errors.New("not found")
			},
			want: DefaultCandidateServers[0],
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := ResolveServerURL(tt.args, tt.getenv, tt.readFile); got != tt.want {
				t.Errorf("ResolveServerURL() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestResolveServerURLWithDiscoverer(t *testing.T) {
	got := ResolveServerURLWithDiscoverer(
		[]string{"/tmp/foliocast-arm"},
		func(k string) string { return "" },
		func(p string) ([]byte, error) { return nil, errors.New("no file") },
		func() (string, error) { return "http://192.168.86.77:8000", nil },
	)
	if got != "http://192.168.86.77:8000" {
		t.Errorf("ResolveServerURLWithDiscoverer() = %q", got)
	}
}

func TestGetServerURL_EnvOverride(t *testing.T) {
	originalArgs := os.Args
	os.Args = []string{"/tmp/foliocast-arm"}
	defer func() { os.Args = originalArgs }()

	t.Setenv("FOLIOCAST_SERVER", "http://env-injected:8000")
	if got := GetServerURL(); got != "http://env-injected:8000" {
		t.Errorf("GetServerURL() = %q, want env override", got)
	}
}

func TestGetServerURL_DefaultFallback(t *testing.T) {
	originalArgs := os.Args
	os.Args = []string{"/tmp/foliocast-arm"}
	defer func() { os.Args = originalArgs }()

	t.Setenv("FOLIOCAST_SERVER", "")
	GetServerURL()
}

func TestResolveRunMode(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want RunMode
	}{
		{"default resident", []string{"/tmp/foliocast-arm"}, ModeResident},
		{"explicit resident", []string{"/tmp/foliocast-arm", "-resident"}, ModeResident},
		{"oneshot", []string{"/tmp/foliocast-arm", "-oneshot"}, ModeOneshot},
		{"oneshot double dash", []string{"/tmp/foliocast-arm", "--oneshot"}, ModeOneshot},
		{"sleep", []string{"/tmp/foliocast-arm", "-sleep"}, ModeSleep},
		{"sleep-suspend flag", []string{"/tmp/foliocast-arm", "-sleep-suspend"}, ModeSleepSuspend},
		{"sleep + suspend combo", []string{"/tmp/foliocast-arm", "-sleep", "-suspend"}, ModeSleepSuspend},
		{"oneshot wins over sleep", []string{"/tmp/foliocast-arm", "-sleep", "-oneshot"}, ModeOneshot},
		{"resident after sleep", []string{"/tmp/foliocast-arm", "-sleep", "-resident"}, ModeResident},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := ResolveRunMode(tt.args); got != tt.want {
				t.Errorf("ResolveRunMode(%v) = %v, want %v", tt.args, got, tt.want)
			}
		})
	}
}

func TestModeFlagsAndStrings(t *testing.T) {
	cases := map[string][]string{
		"resident":      {"-resident"},
		"oneshot":       {"-oneshot"},
		"sleep":         {"-sleep"},
		"sleep-suspend": {"-sleep-suspend"},
		"bogus":         nil,
	}
	for name, want := range cases {
		got := modeFlags(name)
		if len(got) != len(want) {
			t.Errorf("modeFlags(%q) = %v, want %v", name, got, want)
			continue
		}
		for i := range want {
			if got[i] != want[i] {
				t.Errorf("modeFlags(%q) = %v, want %v", name, got, want)
			}
		}
	}

	origMode := currentRunMode
	defer func() { currentRunMode = origMode }()
	for mode, want := range map[RunMode]string{
		ModeResident:     "resident",
		ModeOneshot:      "oneshot",
		ModeSleep:        "sleep",
		ModeSleepSuspend: "sleep-suspend",
	} {
		currentRunMode = mode
		if got := currentModeName(); got != want {
			t.Errorf("currentModeName() = %q, want %q", got, want)
		}
	}
}

func TestResolveViewMode(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want string
	}{
		{"default auto", []string{"/tmp/foliocast-arm"}, "auto"},
		{"space flag", []string{"/tmp/foliocast-arm", "-view", "transit_bus"}, "transit_bus"},
		{"double dash", []string{"/tmp/foliocast-arm", "--view", "transit_rail"}, "transit_rail"},
		{"equals flag", []string{"/tmp/foliocast-arm", "-view=micromobility"}, "micromobility"},
		{"case insensitive", []string{"/tmp/foliocast-arm", "-view=WEATHER"}, "weather"},
		{"custom id", []string{"/tmp/foliocast-arm", "--view", "home_assistant-1"}, "home_assistant-1"},
		{"invalid rejected", []string{"/tmp/foliocast-arm", "-view=../evil"}, "auto"},
		{"empty fallback", []string{"/tmp/foliocast-arm", "-view="}, "auto"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := ResolveViewMode(tt.args); got != tt.want {
				t.Errorf("ResolveViewMode() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestResolveServerURLWithDiscoverer_CandidateProbeWithContext(t *testing.T) {
	origCandidates := DefaultCandidateServers
	defer func() { DefaultCandidateServers = origCandidates }()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/identity" {
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"service":"foliocast"}`))
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	DefaultCandidateServers = []string{srv.URL}
	got := ResolveServerURLWithDiscoverer(
		[]string{"/tmp/foliocast-arm"},
		func(string) string { return "" },
		func(string) ([]byte, error) { return nil, os.ErrNotExist },
		func() (string, error) { return "", os.ErrNotExist },
	)
	if got != srv.URL {
		t.Errorf("got %q, want %q", got, srv.URL)
	}
}

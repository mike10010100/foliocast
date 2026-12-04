package main

import (
	"testing"
	"time"
)

func TestCycleViewMode(t *testing.T) {
	t.Run("Default auto cycles policy views cleanly", func(t *testing.T) {
		tc := NewTrackerClient("http://localhost:8000", "auto")
		tc.lastRenderedView = "transit_bus"

		if got := tc.cycleViewMode(); got != "transit_rail" {
			t.Errorf("cycleViewMode() = %q, want transit_rail", got)
		}
		if got := tc.cycleViewMode(); got != "micromobility" {
			t.Errorf("cycleViewMode() = %q, want micromobility", got)
		}
		if got := tc.cycleViewMode(); got != "weather" {
			t.Errorf("cycleViewMode() = %q, want weather", got)
		}
		if got := tc.cycleViewMode(); got != "transit_bus" {
			t.Errorf("cycleViewMode() = %q, want transit_bus", got)
		}
	})

	t.Run("Manual hold expiration reverts to auto", func(t *testing.T) {
		tc := NewTrackerClient("http://localhost:8000", "auto")
		tc.setExplicitViewMode("transit_rail")
		if tc.getViewMode() != "transit_rail" {
			t.Fatalf("getViewMode() = %q, want transit_rail", tc.getViewMode())
		}

		tc.mu.Lock()
		tc.overlay.HoldUntil = time.Now().Add(-1 * time.Minute)
		tc.overlay.FastUntil = time.Now().Add(-1 * time.Minute)
		tc.mu.Unlock()
		if tc.getViewMode() != "auto" {
			t.Errorf("getViewMode() after hold = %q, want auto", tc.getViewMode())
		}
	})
}

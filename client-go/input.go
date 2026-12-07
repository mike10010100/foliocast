package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"time"
)

const maxButtonViews = 5

func (tc *TrackerClient) activeButtonViews() []string {
	views := tc.currentPolicy().Views
	if len(views) == 0 {
		return []string{"transit_bus", "transit_rail", "micromobility", "weather"}
	}
	if len(views) > maxButtonViews {
		return views[:maxButtonViews]
	}
	return views
}

// configureGestureHandlers wires dynamic view-slot and interactive-gated handlers.
func (tc *TrackerClient) configureGestureHandlers(gd *GestureDetector, cancel context.CancelFunc) {
	isInteractive := func() bool {
		return tc.getPresentation() == "interactive" || tc.inSession()
	}
	refresh := func() {
		tc.noteTouch()
		select {
		case tc.refreshCh <- struct{}{}:
		default:
		}
	}

	gd.OnLog = func(msg string) { tc.logRemote(msg) }

	gd.OnSingleTap = func(x, y int32) {
		tc.noteTouch()
	}
	gd.OnDoubleTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		tc.dataInteraction()
		tc.logRemote(fmt.Sprintf("Double tap at (%d, %d)! Refreshing...", x, y))
		refresh()
	}
	gd.OnTopRightTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		tc.dataInteraction()
		tc.logRemote(fmt.Sprintf("Top-Right corner tapped at (%d, %d)! Refreshing...", x, y))
		refresh()
	}
	gd.OnTopLeftTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		tc.dataInteraction()
		tc.logRemote(fmt.Sprintf("Top-Left corner tapped at (%d, %d)! Refreshing...", x, y))
		refresh()
	}
	gd.OnBottomLeftTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		newMode := tc.cycleViewMode()
		tc.logRemote(fmt.Sprintf("Bottom-Left corner tapped at (%d, %d)! View cycled to: %s.", x, y, newMode))
		refresh()
	}
	gd.OnViewSlotTap = func(slotIdx int, x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		views := tc.activeButtonViews()
		if slotIdx < 0 || slotIdx >= len(views) {
			return
		}
		target := views[slotIdx]
		newMode := tc.setExplicitViewMode(target)
		tc.logRemote(fmt.Sprintf("Slot %d tapped at (%d, %d)! View set to: %s.", slotIdx, x, y, newMode))
		refresh()
	}
	gd.OnBrightnessTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		tc.noteTouch()
		tc.logRemote(fmt.Sprintf("BRIGHTNESS button tapped at (%d, %d)! Cycling frontlight...", x, y))
		tc.cycleFrontlight()
	}
	gd.OnRefreshTap = func(x, y int32) {
		if !isInteractive() {
			tc.noteTouch()
			return
		}
		tc.dataInteraction()
		tc.logRemote(fmt.Sprintf("REFRESH button tapped at (%d, %d)! Refreshing...", x, y))
		refresh()
	}
}

// runEventLoop dispatches multiplexed input events to the gesture detector.
func (tc *TrackerClient) runEventLoop(ctx context.Context, cancel context.CancelFunc, eventCh <-chan RawEventMsg) {
	cfg := GestureConfigForHeight(DesignHeightForPanel(tc.getPanelSize()))
	cfg.Transform = tc.rawTouchToDesign
	cfg.SlotCount = func() int {
		return len(tc.activeButtonViews())
	}
	gd := NewGestureDetector(cfg)
	defer gd.Stop()
	tc.configureGestureHandlers(gd, cancel)

	for {
		select {
		case <-ctx.Done():
			return
		case ev := <-eventCh:
			if IsPowerKeyEvent(ev) {
				if tc.exitOnPowerKey {
					tc.logRemote(fmt.Sprintf("Power button pressed on %s! Exiting...", ev.Device))
					cancel()
					return
				}
				tc.logRemote("Power key pressed (dedicated dashboard mode).")
				select {
				case tc.powerWakeCh <- struct{}{}:
				default:
				}
				continue
			}
			gd.ProcessEvent(ev)
		}
	}
}

// startInputListeners opens ALL /dev/input/event* devices and multiplexes events into eventCh.
func (tc *TrackerClient) startInputListeners(ctx context.Context, cancel context.CancelFunc) {
	_ = tc.getPanelSize()

	matches, err := globInputs("/dev/input/event*")
	if err != nil || len(matches) == 0 {
		matches = []string{"/dev/input/event0", "/dev/input/event1", "/dev/input/event2"}
	}

	tc.logRemote(fmt.Sprintf("Found input devices: %v", matches))
	eventCh := make(chan RawEventMsg, 128)

	for _, devPath := range matches {
		f, err := osOpen(devPath)
		if err != nil {
			continue
		}
		tc.logRemote(fmt.Sprintf("Opened input device listener on %s", devPath))

		tc.wg.Add(1)
		go func(path string, file *os.File) {
			defer tc.wg.Done()
			defer file.Close()

			closeDone := make(chan struct{})
			defer close(closeDone)
			go func() {
				select {
				case <-ctx.Done():
					_ = file.Close()
				case <-closeDone:
				}
			}()

			buf := make([]byte, 512)
			consecutiveErrs := 0

			for {
				select {
				case <-ctx.Done():
					return
				default:
				}

				n, err := file.Read(buf)
				if err != nil {
					select {
					case <-ctx.Done():
						return
					default:
					}
					consecutiveErrs++
					backoffDelay := 100 * time.Millisecond
					if consecutiveErrs > 10 {
						backoffDelay = 500 * time.Millisecond
					}
					select {
					case <-ctx.Done():
						return
					case <-time.After(backoffDelay):
					}
					continue
				}
				consecutiveErrs = 0

				for _, ev := range ParseInputEvents(buf, n, path) {
					select {
					case eventCh <- ev:
					default:
					}
				}
			}
		}(devPath, f)
	}

	tc.wg.Add(1)
	go func() {
		defer tc.wg.Done()
		tc.runEventLoop(ctx, cancel, eventCh)
	}()
}

// startPowerListener watches for power button sleep events via lipc.
func (tc *TrackerClient) startPowerListener(ctx context.Context, exitCancel context.CancelFunc) {
	for {
		select {
		case <-ctx.Done():
			return
		default:
		}

		cmd := execCommandContext(ctx, "lipc-wait-event", "com.lab126.powerd", "goingToScreenSaver")
		cmd.Stdout = io.Discard
		cmd.Stderr = io.Discard
		if err := cmd.Run(); err == nil {
			tc.logRemote("powerd goingToScreenSaver event received! Exiting...")
			exitCancel()
			return
		}
		if ctx.Err() != nil {
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(100 * time.Millisecond):
		}
	}
}

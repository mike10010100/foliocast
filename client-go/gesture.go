package main

import (
	"sync"
	"time"
)

// DesignWidth mirrors the renderer's logical 800px coordinate space.
const DesignWidth = 800

// DesignHeightForPanel computes the logical design height matching the server's
// native aspect-ratio scaling (`round(800 * LandscapeH / LandscapeW)`).
func DesignHeightForPanel(p PanelSize) int32 {
	if p.LandscapeW <= 0 || p.LandscapeH <= 0 {
		return 600
	}
	h := int32((float64(DesignWidth)*float64(p.LandscapeH))/float64(p.LandscapeW) + 0.5)
	if h < 200 {
		return 480
	}
	return h
}

// GestureDetectorConfig specifies thresholds and timing windows for gesture recognition.
type GestureDetectorConfig struct {
	BottomBarThresholdY int32
	BarStartX           int32
	BarEndX             int32
	BarGap              int32

	// Header action cluster (fixed design coordinates, immune to clock/date width)
	BrightnessXMin int32
	BrightnessXMax int32
	BrightnessYMax int32

	RefreshXMin int32
	RefreshXMax int32
	RefreshYMax int32

	TopRightThresholdX   int32
	TopRightThresholdY   int32
	TopLeftThresholdX    int32
	TopLeftThresholdY    int32
	BottomLeftThresholdX int32
	BottomLeftThresholdY int32

	DoubleTapWindow   time.Duration
	DebounceDuration  time.Duration
	SingleTapDelay    time.Duration
	InactivityTimeout time.Duration

	// Transform maps raw evdev coordinates to logical design coordinates.
	Transform func(rawX, rawY int32) (designX, designY int32)
	// SlotCount returns the active bottom-bar view tab count (1..5 views).
	SlotCount func() int
}

// DefaultGestureConfig constructs layout thresholds for the given logical height
// (600 for 4:3 PW5 panels, 480 for 5:3 panels).
func DefaultGestureConfig() GestureDetectorConfig {
	return GestureConfigForHeight(600)
}

// GestureConfigForHeight builds panel-accurate thresholds for a logical height.
func GestureConfigForHeight(designH int32) GestureDetectorConfig {
	if designH < 200 {
		designH = 600
	}
	return GestureDetectorConfig{
		DoubleTapWindow:     380 * time.Millisecond,
		SingleTapDelay:      200 * time.Millisecond,
		InactivityTimeout:   100 * time.Millisecond,
		DebounceDuration:    80 * time.Millisecond,
		BottomBarThresholdY: designH - 48,
		BarStartX:           20,
		BarEndX:             DesignWidth - 20,
		BarGap:              10,
		BrightnessXMin:      556,
		BrightnessXMax:      604,
		BrightnessYMax:      72,
		RefreshXMin:         605,
		RefreshXMax:         652,
		RefreshYMax:         72,
		TopRightThresholdX:  652,
		TopRightThresholdY:  72,
		TopLeftThresholdX:   160,
		TopLeftThresholdY:   72,
	}
}

// GestureDetector handles tap recognition, dynamic slot hit-testing, and debouncing.
type GestureDetector struct {
	cfg               GestureDetectorConfig
	curX              int32
	curY              int32
	rawX              int32
	rawY              int32
	touchActive       bool
	tapEmitted        bool
	awaitingRelease   bool
	inactivityFiredAt time.Time
	inactivityTimer   *time.Timer
	singleTapTimer    *time.Timer
	lastTapTime       time.Time
	lastTriggerTime   time.Time
	mu                sync.Mutex

	OnSingleTap     func(x, y int32)
	OnDoubleTap     func(x, y int32)
	OnTopRightTap   func(x, y int32)
	OnTopLeftTap    func(x, y int32)
	OnBottomLeftTap func(x, y int32)
	OnViewSlotTap   func(slotIdx int, x, y int32)
	OnBrightnessTap func(x, y int32)
	OnRefreshTap    func(x, y int32)
	OnLog           func(msg string)
}

// NewGestureDetector creates an initialized GestureDetector.
func NewGestureDetector(cfg GestureDetectorConfig) *GestureDetector {
	return &GestureDetector{cfg: cfg}
}

func (gd *GestureDetector) log(msg string) {
	if gd.OnLog != nil {
		gd.OnLog(msg)
	}
}

// bottomBarSlot maps a design-space X coordinate onto [0, totalSlots-1], matching
// server/canvas.py draw_bottom_button_bar 1:1.
func (gd *GestureDetector) bottomBarSlot(x int32, totalSlots int) int {
	if totalSlots <= 1 {
		return 0
	}
	startX := gd.cfg.BarStartX
	endX := gd.cfg.BarEndX
	if endX <= startX {
		startX, endX = 20, DesignWidth-20
	}
	gap := gd.cfg.BarGap
	totalW := endX - startX
	colW := (totalW - int32(totalSlots-1)*gap) / int32(totalSlots)
	if colW <= 0 {
		return 0
	}
	for i := 0; i < totalSlots-1; i++ {
		boundary := startX + int32(i+1)*colW + int32(i)*gap + gap/2
		if x < boundary {
			return i
		}
	}
	return totalSlots - 1
}

// TriggerTap processes a completed tap at the given timestamp.
// Callbacks always execute outside gd.mu to avoid blocking the input pump.
func (gd *GestureDetector) TriggerTap(now time.Time) {
	gd.mu.Lock()

	if !gd.lastTriggerTime.IsZero() && now.Sub(gd.lastTriggerTime) < gd.cfg.DebounceDuration {
		gd.mu.Unlock()
		return
	}
	gd.lastTriggerTime = now

	x, y := gd.curX, gd.curY

	// 1. Dynamic Bottom View Bar (pure view tabs: slots 0..N-1)
	if gd.cfg.BottomBarThresholdY > 0 && y >= gd.cfg.BottomBarThresholdY {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}

		totalSlots := 4
		if gd.cfg.SlotCount != nil {
			if n := gd.cfg.SlotCount(); n >= 1 {
				totalSlots = n
			}
		}
		slot := gd.bottomBarSlot(x, totalSlots)
		viewSlotCb := gd.OnViewSlotTap
		fallbackCb := gd.OnBottomLeftTap
		gd.mu.Unlock()

		switch {
		case viewSlotCb != nil:
			viewSlotCb(slot, x, y)
		case fallbackCb != nil:
			fallbackCb(x, y)
		}
		return
	}

	// 2. Header Brightness Toggle Button
	if gd.cfg.BrightnessXMin > 0 && x >= gd.cfg.BrightnessXMin && x <= gd.cfg.BrightnessXMax && y <= gd.cfg.BrightnessYMax {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}
		cb := gd.OnBrightnessTap
		gd.mu.Unlock()
		if cb != nil {
			cb(x, y)
		}
		return
	}

	// 3. Header Refresh Button
	if gd.cfg.RefreshXMin > 0 && x >= gd.cfg.RefreshXMin && x <= gd.cfg.RefreshXMax && y <= gd.cfg.RefreshYMax {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}
		cb := gd.OnRefreshTap
		gd.mu.Unlock()
		if cb != nil {
			cb(x, y)
		}
		return
	}

	// 4. Header Corner Touch Zones (Top-Right clock/date acts as forgiving Refresh)
	if gd.cfg.TopRightThresholdY > 0 && x > gd.cfg.TopRightThresholdX && y <= gd.cfg.TopRightThresholdY {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}
		cb := gd.OnTopRightTap
		gd.mu.Unlock()
		if cb != nil {
			cb(x, y)
		}
		return
	}

	if gd.cfg.TopLeftThresholdY > 0 && x < gd.cfg.TopLeftThresholdX && y <= gd.cfg.TopLeftThresholdY {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}
		cb := gd.OnTopLeftTap
		gd.mu.Unlock()
		if cb != nil {
			cb(x, y)
		}
		return
	}

	if gd.cfg.BottomLeftThresholdX > 0 && gd.cfg.BottomLeftThresholdY > 0 && x < gd.cfg.BottomLeftThresholdX && y > gd.cfg.BottomLeftThresholdY {
		if gd.singleTapTimer != nil {
			gd.singleTapTimer.Stop()
		}
		gd.lastTapTime = time.Time{}
		cb := gd.OnBottomLeftTap
		gd.mu.Unlock()
		if cb != nil {
			cb(x, y)
		}
		return
	}

	// 4. Double-Tap Check
	if !gd.lastTapTime.IsZero() {
		sinceLast := now.Sub(gd.lastTapTime)
		if sinceLast < gd.cfg.DoubleTapWindow && sinceLast > gd.cfg.DebounceDuration/2 {
			if gd.singleTapTimer != nil {
				gd.singleTapTimer.Stop()
			}
			gd.lastTapTime = time.Time{}
			cb := gd.OnDoubleTap
			gd.mu.Unlock()
			if cb != nil {
				cb(x, y)
			}
			return
		}
	}
	gd.lastTapTime = now

	// 5. Single Tap
	if gd.singleTapTimer != nil {
		gd.singleTapTimer.Stop()
	}
	singleCb := gd.OnSingleTap
	gd.singleTapTimer = time.AfterFunc(gd.cfg.SingleTapDelay, func() {
		if singleCb != nil {
			singleCb(x, y)
		}
	})
	gd.mu.Unlock()
}

// ProcessEvent feeds an evdev input event into the gesture detector safely.
func (gd *GestureDetector) ProcessEvent(ev RawEventMsg) {
	gd.mu.Lock()
	prevRawX, prevRawY := gd.rawX, gd.rawY
	transform := gd.cfg.Transform
	gd.mu.Unlock()

	if rawX, rawY, updated := ExtractCoordinates(ev, prevRawX, prevRawY); updated {
		dx, dy := rawX, rawY
		if transform != nil {
			dx, dy = transform(rawX, rawY)
		}
		gd.mu.Lock()
		gd.rawX = rawX
		gd.rawY = rawY
		gd.curX = dx
		gd.curY = dy
		gd.mu.Unlock()
	}

	if !IsTouchEvent(ev) {
		return
	}

	isTouchDown := (ev.EvType == EV_KEY && (ev.EvCode == BTN_TOUCH || ev.EvCode == BTN_LEFT) && ev.EvValue == 1) ||
		(ev.EvType == EV_ABS && ev.EvCode == ABS_MT_TRACKING_ID && ev.EvValue >= 0)
	isTouchRelease := IsExplicitTouchRelease(ev)

	gd.mu.Lock()
	if isTouchDown {
		gd.tapEmitted = false
		gd.awaitingRelease = false
	} else if !isTouchRelease && !gd.touchActive {
		if !gd.awaitingRelease || time.Since(gd.inactivityFiredAt) > gd.cfg.DoubleTapWindow {
			gd.tapEmitted = false
			gd.awaitingRelease = false
		}
	}
	gd.touchActive = !isTouchRelease

	if gd.inactivityTimer != nil {
		gd.inactivityTimer.Stop()
	}

	if !isTouchRelease {
		gd.inactivityTimer = time.AfterFunc(gd.cfg.InactivityTimeout, func() {
			gd.mu.Lock()
			if gd.touchActive && !gd.tapEmitted {
				gd.tapEmitted = true
				gd.touchActive = false
				gd.awaitingRelease = true
				gd.inactivityFiredAt = time.Now()
				gd.mu.Unlock()
				gd.TriggerTap(time.Now())
				return
			}
			gd.mu.Unlock()
		})
		gd.mu.Unlock()
		return
	}

	shouldTrigger := !gd.tapEmitted
	gd.tapEmitted = true
	gd.awaitingRelease = false
	gd.mu.Unlock()

	if shouldTrigger {
		gd.TriggerTap(time.Now())
	}
}

// Stop cancels any pending gesture timers.
func (gd *GestureDetector) Stop() {
	gd.mu.Lock()
	defer gd.mu.Unlock()
	if gd.inactivityTimer != nil {
		gd.inactivityTimer.Stop()
	}
	if gd.singleTapTimer != nil {
		gd.singleTapTimer.Stop()
	}
}

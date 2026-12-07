package main

import (
	"sync"
	"testing"
	"time"
)

func TestDesignHeightForPanel(t *testing.T) {
	if h := DesignHeightForPanel(PanelSize{LandscapeW: 1648, LandscapeH: 1236}); h != 600 {
		t.Errorf("PW5 design height = %d, want 600", h)
	}
	if h := DesignHeightForPanel(PanelSize{LandscapeW: 800, LandscapeH: 480}); h != 480 {
		t.Errorf("800x480 design height = %d, want 480", h)
	}
	if h := DesignHeightForPanel(PanelSize{}); h != 600 {
		t.Errorf("zero panel design height = %d, want 600", h)
	}
}

func TestGestureDetectorSingleAndDoubleTap(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.DoubleTapWindow = 100 * time.Millisecond
	cfg.SingleTapDelay = 30 * time.Millisecond
	cfg.DebounceDuration = 10 * time.Millisecond

	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var (
		singleTaps, doubleTaps int
		mu                     sync.Mutex
	)
	gd.OnSingleTap = func(x, y int32) {
		mu.Lock()
		singleTaps++
		mu.Unlock()
	}
	gd.OnDoubleTap = func(x, y int32) {
		mu.Lock()
		doubleTaps++
		mu.Unlock()
	}

	gd.curX, gd.curY = 400, 300
	t0 := time.Now()
	gd.TriggerTap(t0)
	time.Sleep(55 * time.Millisecond)

	// Double tap
	t1 := t0.Add(150 * time.Millisecond)
	gd.TriggerTap(t1)
	gd.TriggerTap(t1.Add(40 * time.Millisecond))
	time.Sleep(55 * time.Millisecond)

	mu.Lock()
	defer mu.Unlock()
	if singleTaps != 1 || doubleTaps != 1 {
		t.Errorf("single=%d double=%d, want 1, 1", singleTaps, doubleTaps)
	}
}

func TestGestureDetectorCornerAndHeaderTaps(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.DebounceDuration = 5 * time.Millisecond
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var tr, tl, bl, bright, refresh int
	gd.OnTopRightTap = func(x, y int32) { tr++ }
	gd.OnTopLeftTap = func(x, y int32) { tl++ }
	gd.OnBottomLeftTap = func(x, y int32) { bl++ }
	gd.OnBrightnessTap = func(x, y int32) { bright++ }
	gd.OnRefreshTap = func(x, y int32) { refresh++ }

	t0 := time.Now()
	// Forgiving clock/date area (x > 652, y <= 72) triggers TopRight -> Refresh
	gd.curX, gd.curY = 720, 40
	gd.TriggerTap(t0)
	// Top-left header badge (x < 160, y <= 72)
	gd.curX, gd.curY = 50, 40
	gd.TriggerTap(t0.Add(20 * time.Millisecond))
	// Header Brightness button (x: 556..604, y <= 72)
	gd.curX, gd.curY = 580, 32
	gd.TriggerTap(t0.Add(40 * time.Millisecond))
	// Header Refresh button (x: 605..652, y <= 72)
	gd.curX, gd.curY = 628, 32
	gd.TriggerTap(t0.Add(60 * time.Millisecond))
	// Bottom-left corner is disabled by default so card taps never hijack views
	gd.curX, gd.curY = 50, 520
	gd.TriggerTap(t0.Add(80 * time.Millisecond))

	if tr != 1 || tl != 1 || bright != 1 || refresh != 1 || bl != 0 {
		t.Errorf("tr=%d tl=%d bright=%d refresh=%d bl=%d, want 1,1,1,1,0", tr, tl, bright, refresh, bl)
	}

	// Explicit opt-in BottomLeftThreshold still fires when configured
	cfgBL := DefaultGestureConfig()
	cfgBL.DebounceDuration = 5 * time.Millisecond
	cfgBL.BottomLeftThresholdX = 160
	cfgBL.BottomLeftThresholdY = 480
	gdBL := NewGestureDetector(cfgBL)
	defer gdBL.Stop()
	gdBL.OnBottomLeftTap = func(x, y int32) { bl++ }
	gdBL.curX, gdBL.curY = 50, 520
	gdBL.TriggerTap(t0.Add(100 * time.Millisecond))
	if bl != 1 {
		t.Errorf("opt-in bottom-left bl=%d, want 1", bl)
	}
}

func TestGestureDetectorDynamicBottomBarSlots(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.DebounceDuration = 5 * time.Millisecond
	slots := 4
	cfg.SlotCount = func() int { return slots }
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var gotSlots []int
	var refreshCount int
	gd.OnViewSlotTap = func(slot int, x, y int32) { gotSlots = append(gotSlots, slot) }
	gd.OnRefreshTap = func(x, y int32) { refreshCount++ }

	// 4-tab view bar: all 4 slots map to view indices 0..3 (Refresh lives in the header)
	t0 := time.Now()
	for i, x := range []int32{80, 300, 490, 700} {
		gd.curX, gd.curY = x, 580
		gd.TriggerTap(t0.Add(time.Duration(i*20) * time.Millisecond))
	}
	if len(gotSlots) != 4 || gotSlots[0] != 0 || gotSlots[1] != 1 || gotSlots[2] != 2 || gotSlots[3] != 3 || refreshCount != 0 {
		t.Errorf("4-slot bar: slots=%v refresh=%d", gotSlots, refreshCount)
	}

	// Dynamic 5-slot view bar (5 views, no refresh slot)
	slots = 5
	gotSlots = nil
	t1 := t0.Add(200 * time.Millisecond)
	for i, x := range []int32{60, 230, 400, 560, 720} {
		gd.curX, gd.curY = x, 580
		gd.TriggerTap(t1.Add(time.Duration(i*20) * time.Millisecond))
	}
	if len(gotSlots) != 5 || gotSlots[0] != 0 || gotSlots[1] != 1 || gotSlots[2] != 2 || gotSlots[3] != 3 || gotSlots[4] != 4 {
		t.Errorf("5-slot bar: slots=%v", gotSlots)
	}

	// Dynamic 3-slot view bar (3 views)
	slots = 3
	gotSlots = nil
	t2 := t1.Add(200 * time.Millisecond)
	for i, x := range []int32{120, 400, 700} {
		gd.curX, gd.curY = x, 580
		gd.TriggerTap(t2.Add(time.Duration(i*20) * time.Millisecond))
	}
	if len(gotSlots) != 3 || gotSlots[0] != 0 || gotSlots[1] != 1 || gotSlots[2] != 2 {
		t.Errorf("3-slot bar: slots=%v", gotSlots)
	}
}

func TestGestureDetectorProcessEventTransformAndInactivity(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.InactivityTimeout = 20 * time.Millisecond
	cfg.SingleTapDelay = 20 * time.Millisecond
	cfg.DebounceDuration = 5 * time.Millisecond
	cfg.Transform = func(px, py int32) (int32, int32) {
		scale := 1648.0 / 800.0
		return int32((1648.0-1.0-float64(py))/scale + 0.5), int32(float64(px)/scale + 0.5)
	}
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	slotHit := -1
	gd.OnViewSlotTap = func(slot int, x, y int32) { slotHit = slot }
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_X, EvValue: 1197})
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_Y, EvValue: 1032})
	gd.ProcessEvent(RawEventMsg{EvType: EV_KEY, EvCode: BTN_TOUCH, EvValue: 0})
	if slotHit != 1 {
		t.Fatalf("expected slot 1 hit, got %d", slotHit)
	}

	// Inactivity fallback on main area
	var mu sync.Mutex
	single := 0
	gd.OnSingleTap = func(x, y int32) {
		mu.Lock()
		single++
		mu.Unlock()
	}
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_X, EvValue: 600})
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_Y, EvValue: 800})
	time.Sleep(70 * time.Millisecond)
	mu.Lock()
	if single != 1 {
		t.Errorf("expected inactivity single tap, got %d", single)
	}
	mu.Unlock()
}

func TestGestureDetectorLogAndNilCallbacks(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.DebounceDuration = 5 * time.Millisecond
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var logged []string
	gd.OnLog = func(msg string) { logged = append(logged, msg) }
	gd.log("hello")
	if len(logged) != 1 {
		t.Fatal("expected log callback")
	}

	// Nil-safe triggers across bottom bar, header brightness/refresh, and corners
	gd2 := NewGestureDetector(cfg)
	gd2.log("ok")
	for i, pt := range [][2]int32{{100, 580}, {700, 580}, {580, 30}, {628, 30}, {720, 40}, {50, 40}} {
		gd2.curX, gd2.curY = pt[0], pt[1]
		gd2.TriggerTap(time.Now().Add(time.Duration(i*20) * time.Millisecond))
	}
}

func TestGestureDetector_SlowTapDoesNotDoubleFire(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.InactivityTimeout = 25 * time.Millisecond
	cfg.DebounceDuration = 10 * time.Millisecond
	cfg.DoubleTapWindow = 300 * time.Millisecond
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var mu sync.Mutex
	brightHits := 0
	gd.OnBrightnessTap = func(x, y int32) {
		mu.Lock()
		brightHits++
		mu.Unlock()
	}

	// Finger down on brightness button (580, 32)
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_TRACKING_ID, EvValue: 1})
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_X, EvValue: 580})
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_Y, EvValue: 32})

	// Wait past InactivityTimeout + DebounceDuration so inactivity fires first
	time.Sleep(55 * time.Millisecond)

	// Finger lifts: digitizer emits coordinate jitter right before release
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_POSITION_X, EvValue: 581})
	gd.ProcessEvent(RawEventMsg{EvType: EV_ABS, EvCode: ABS_MT_TRACKING_ID, EvValue: -1})

	mu.Lock()
	defer mu.Unlock()
	if brightHits != 1 {
		t.Fatalf("slow tap fired brightness %d times, want 1", brightHits)
	}
}

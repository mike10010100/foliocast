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

func TestGestureDetectorCornerAndBrightnessTaps(t *testing.T) {
	cfg := DefaultGestureConfig()
	cfg.DebounceDuration = 5 * time.Millisecond
	gd := NewGestureDetector(cfg)
	defer gd.Stop()

	var tr, tl, bl, bright int
	gd.OnTopRightTap = func(x, y int32) { tr++ }
	gd.OnTopLeftTap = func(x, y int32) { tl++ }
	gd.OnBottomLeftTap = func(x, y int32) { bl++ }
	gd.OnBrightnessTap = func(x, y int32) { bright++ }

	t0 := time.Now()
	gd.curX, gd.curY = 720, 40
	gd.TriggerTap(t0)
	gd.curX, gd.curY = 50, 40
	gd.TriggerTap(t0.Add(20 * time.Millisecond))
	gd.curX, gd.curY = 50, 520
	gd.TriggerTap(t0.Add(40 * time.Millisecond))
	gd.curX, gd.curY = 620, 30
	gd.TriggerTap(t0.Add(60 * time.Millisecond))

	if tr != 1 || tl != 1 || bl != 1 || bright != 1 {
		t.Errorf("tr=%d tl=%d bl=%d bright=%d, want all 1", tr, tl, bl, bright)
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

	t0 := time.Now()
	for i, x := range []int32{80, 300, 490, 700} {
		gd.curX, gd.curY = x, 580
		gd.TriggerTap(t0.Add(time.Duration(i*20) * time.Millisecond))
	}
	if len(gotSlots) != 3 || gotSlots[0] != 0 || gotSlots[1] != 1 || gotSlots[2] != 2 || refreshCount != 1 {
		t.Errorf("4-slot bar: slots=%v refresh=%d", gotSlots, refreshCount)
	}

	// Dynamic 3-slot bar (2 views + 1 refresh)
	slots = 3
	gotSlots = nil
	refreshCount = 0
	t1 := t0.Add(200 * time.Millisecond)
	for i, x := range []int32{120, 400, 700} {
		gd.curX, gd.curY = x, 580
		gd.TriggerTap(t1.Add(time.Duration(i*20) * time.Millisecond))
	}
	if len(gotSlots) != 2 || gotSlots[0] != 0 || gotSlots[1] != 1 || refreshCount != 1 {
		t.Errorf("3-slot bar: slots=%v refresh=%d", gotSlots, refreshCount)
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

	// Nil-safe triggers
	gd2 := NewGestureDetector(cfg)
	gd2.log("ok")
	for i, pt := range [][2]int32{{100, 580}, {700, 580}, {620, 30}, {720, 40}, {50, 40}, {50, 520}} {
		gd2.curX, gd2.curY = pt[0], pt[1]
		gd2.TriggerTap(time.Now().Add(time.Duration(i*20) * time.Millisecond))
	}
}

"use strict";

import RFB from "../../../core/rfb.js";

const TAP_MAX_MOVE = 10;
const TAP_MAX_MS = 320;
const LONGPRESS_MS = 480;
const SCROLL_STEP = 22;
const PINCH_THRESHOLD = 14;
const TRACKPAD_GAIN = 1.5;

export function TouchController({elScreen, getRfb, isConnected, getMode, onZoomChange}) {
	let zoom = 1;
	let panX = 0;
	let panY = 0;

	// Virtual framebuffer cursor (used by trackpad mode & mouse OSD)
	let fbCursor = {x: 0, y: 0};
	let cursorInit = false;

	// Active touch gesture state
	let gesture = null;
	let longPressTimer = null;
	let trackpadDragHeld = false;

	const elOverlay = elScreen.parentElement || elScreen;
	const elCursor = document.createElement("div");
	elCursor.id = "vnc-trackpad-cursor";
	elCursor.className = "hidden";
	elOverlay.appendChild(elCursor);

	function getCanvas() {
		return elScreen.querySelector("canvas");
	}

	function getWrapper() {
		return elScreen.firstElementChild;
	}

	function isViewOnly() {
		const rfb = getRfb();
		return !rfb || !isConnected() || rfb.viewOnly;
	}

	function clamp(v, lo, hi) {
		return Math.max(lo, Math.min(hi, v));
	}

	function clientToFb(clientX, clientY) {
		const c = getCanvas();
		if (!c || !c.width || !c.height) return {x: 0, y: 0};
		const r = c.getBoundingClientRect();
		if (!r.width || !r.height) return {x: 0, y: 0};
		return {
			x: clamp(Math.round(((clientX - r.left) / r.width) * c.width), 0, c.width - 1),
			y: clamp(Math.round(((clientY - r.top) / r.height) * c.height), 0, c.height - 1),
		};
	}

	function fbToScreen(fbX, fbY) {
		const c = getCanvas();
		if (!c || !c.width || !c.height) return {x: 0, y: 0};
		const cr = c.getBoundingClientRect();
		const sr = elScreen.getBoundingClientRect();
		return {
			x: cr.left - sr.left + (fbX / c.width) * cr.width,
			y: cr.top - sr.top + (fbY / c.height) * cr.height,
		};
	}

	function syncRfbMousePos(fbX, fbY) {
		const rfb = getRfb();
		if (!rfb || !rfb._display) return;
		const scale = rfb._display.scale || 1;
		rfb._mousePos = {x: Math.round(fbX * scale), y: Math.round(fbY * scale)};
	}

	function sendPointer(fbX, fbY, mask) {
		if (isViewOnly()) return;
		const rfb = getRfb();
		fbCursor = {x: fbX, y: fbY};
		cursorInit = true;
		syncRfbMousePos(fbX, fbY);
		RFB.messages.pointerEvent(rfb._sock, fbX, fbY, mask);
		updateCursorEl();
	}

	function sendWheel(fbX, fbY, bit) {
		if (isViewOnly()) return;
		const rfb = getRfb();
		RFB.messages.pointerEvent(rfb._sock, fbX, fbY, bit);
		RFB.messages.pointerEvent(rfb._sock, fbX, fbY, 0);
	}

	function showRipple(clientX, clientY, right = false) {
		const sr = elOverlay.getBoundingClientRect();
		const el = document.createElement("div");
		el.className = right ? "vnc-ripple vnc-ripple-right" : "vnc-ripple";
		el.style.left = `${clientX - sr.left}px`;
		el.style.top = `${clientY - sr.top}px`;
		elOverlay.appendChild(el);
		el.addEventListener("animationend", () => el.remove(), {once: true});
		setTimeout(() => el.remove(), 500);
	}

	function showRippleAtFb(fbX, fbY, right = false) {
		const sr = elScreen.getBoundingClientRect();
		const p = fbToScreen(fbX, fbY);
		showRipple(sr.left + p.x, sr.top + p.y, right);
	}

	function updateCursorEl() {
		const active = (getMode() === "trackpad" && isConnected());
		elCursor.classList.toggle("hidden", !active);
		if (!active) return;
		const c = getCanvas();
		if (!c) return;
		if (!cursorInit) {
			fbCursor = {x: Math.round(c.width / 2), y: Math.round(c.height / 2)};
			cursorInit = true;
		}
		const p = fbToScreen(fbCursor.x, fbCursor.y);
		elCursor.style.transform = `translate(${p.x}px, ${p.y}px)`;
		elCursor.classList.toggle("dragging", trackpadDragHeld);
	}

	function applyZoomTransform() {
		const wrap = getWrapper();
		if (!wrap) return;
		const sr = elScreen.getBoundingClientRect();
		if (zoom <= 1.01) {
			zoom = 1;
			panX = 0;
			panY = 0;
			wrap.style.transform = "";
			wrap.style.transformOrigin = "";
		} else {
			const minX = sr.width * (1 - zoom);
			const minY = sr.height * (1 - zoom);
			panX = clamp(panX, minX, 0);
			panY = clamp(panY, minY, 0);
			wrap.style.transformOrigin = "0 0";
			wrap.style.transform = `translate(${panX}px, ${panY}px) scale(${zoom})`;
		}
		updateCursorEl();
		onZoomChange?.(zoom);
	}

	function clearLongPress() {
		if (longPressTimer) {
			clearTimeout(longPressTimer);
			longPressTimer = null;
		}
	}

	function touchDist(t1, t2) {
		return Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY);
	}

	function touchMid(t1, t2) {
		return {x: (t1.clientX + t2.clientX) / 2, y: (t1.clientY + t2.clientY) / 2};
	}

	function onTouchStart(ev) {
		if (!getCanvas()) return;
		ev.preventDefault();
		ev.stopImmediatePropagation();
		clearLongPress();

		const rfb = getRfb();
		rfb?.focus();

		const mode = getMode();

		if (ev.touches.length === 1) {
			const t = ev.touches[0];
			const fb = clientToFb(t.clientX, t.clientY);
			gesture = {
				fingers: 1,
				kind: "pending",
				startTime: Date.now(),
				startX: t.clientX,
				startY: t.clientY,
				lastX: t.clientX,
				lastY: t.clientY,
				accX: 0,
				accY: 0,
				fb,
			};

			longPressTimer = setTimeout(() => {
				if (!gesture || gesture.fingers !== 1 || gesture.kind !== "pending") return;
				if (mode === "trackpad") {
					// Long-press in trackpad mode starts left-button drag
					gesture.kind = "trackpad-drag";
					trackpadDragHeld = true;
					sendPointer(fbCursor.x, fbCursor.y, 1);
					showRippleAtFb(fbCursor.x, fbCursor.y, false);
				} else {
					// Long-press in scroll/drag mode triggers right-click
					gesture.kind = "longpress";
					sendPointer(gesture.fb.x, gesture.fb.y, 4);
					sendPointer(gesture.fb.x, gesture.fb.y, 0);
					showRipple(gesture.startX, gesture.startY, true);
				}
			}, LONGPRESS_MS);
		} else if (ev.touches.length === 2) {
			// Release any in-progress 1-finger drag before switching to 2-finger gesture
			if (gesture && (gesture.kind === "drag" || gesture.kind === "trackpad-drag")) {
				trackpadDragHeld = false;
				sendPointer(fbCursor.x, fbCursor.y, 0);
			}
			const [t1, t2] = ev.touches;
			const mid = touchMid(t1, t2);
			const dist = touchDist(t1, t2);
			gesture = {
				fingers: 2,
				kind: "two-pending",
				startTime: Date.now(),
				startMid: mid,
				lastMid: mid,
				startDist: dist,
				lastDist: dist,
				accX: 0,
				accY: 0,
				fb: mode === "trackpad" ? {...fbCursor} : clientToFb(mid.x, mid.y),
			};
		}
	}

	function emitScroll(fb, dx, dy) {
		gesture.accX += dx;
		gesture.accY += dy;
		while (gesture.accY <= -SCROLL_STEP) {
			sendWheel(fb.x, fb.y, 0x10); // swipe up -> scroll down
			gesture.accY += SCROLL_STEP;
		}
		while (gesture.accY >= SCROLL_STEP) {
			sendWheel(fb.x, fb.y, 0x08); // swipe down -> scroll up
			gesture.accY -= SCROLL_STEP;
		}
		while (gesture.accX <= -SCROLL_STEP) {
			sendWheel(fb.x, fb.y, 0x40); // swipe left -> scroll right
			gesture.accX += SCROLL_STEP;
		}
		while (gesture.accX >= SCROLL_STEP) {
			sendWheel(fb.x, fb.y, 0x20); // swipe right -> scroll left
			gesture.accX -= SCROLL_STEP;
		}
	}

	function onTouchMove(ev) {
		if (!gesture) return;
		ev.preventDefault();
		ev.stopImmediatePropagation();

		const mode = getMode();

		if (ev.touches.length === 1 && gesture.fingers === 1) {
			const t = ev.touches[0];
			const dx = t.clientX - gesture.lastX;
			const dy = t.clientY - gesture.lastY;
			const totalMove = Math.hypot(t.clientX - gesture.startX, t.clientY - gesture.startY);
			gesture.lastX = t.clientX;
			gesture.lastY = t.clientY;

			if (gesture.kind === "pending" && totalMove > TAP_MAX_MOVE) {
				clearLongPress();
				if (mode === "trackpad") {
					gesture.kind = "trackpad-move";
				} else if (mode === "drag") {
					gesture.kind = "drag";
					sendPointer(gesture.fb.x, gesture.fb.y, 1);
				} else {
					gesture.kind = (zoom > 1.01 ? "pan" : "scroll");
				}
			}

			if (gesture.kind === "pan") {
				panX += dx;
				panY += dy;
				applyZoomTransform();
			} else if (gesture.kind === "scroll") {
				emitScroll(gesture.fb, dx, dy);
			} else if (gesture.kind === "drag") {
				const fb = clientToFb(t.clientX, t.clientY);
				sendPointer(fb.x, fb.y, 1);
			} else if (gesture.kind === "trackpad-move" || gesture.kind === "trackpad-drag") {
				const c = getCanvas();
				if (!c) return;
				const r = c.getBoundingClientRect();
				const scaleX = (c.width / Math.max(1, r.width)) * TRACKPAD_GAIN;
				const scaleY = (c.height / Math.max(1, r.height)) * TRACKPAD_GAIN;
				const nx = clamp(Math.round(fbCursor.x + dx * scaleX), 0, c.width - 1);
				const ny = clamp(Math.round(fbCursor.y + dy * scaleY), 0, c.height - 1);
				sendPointer(nx, ny, gesture.kind === "trackpad-drag" ? 1 : 0);
			}
		} else if (ev.touches.length === 2 && gesture.fingers === 2) {
			const [t1, t2] = ev.touches;
			const mid = touchMid(t1, t2);
			const dist = touchDist(t1, t2);
			const dx = mid.x - gesture.lastMid.x;
			const dy = mid.y - gesture.lastMid.y;

			if (gesture.kind === "two-pending") {
				const dDist = Math.abs(dist - gesture.startDist);
				const dMid = Math.hypot(mid.x - gesture.startMid.x, mid.y - gesture.startMid.y);
				if (dDist > PINCH_THRESHOLD) {
					gesture.kind = "pinch";
				} else if (dMid > TAP_MAX_MOVE) {
					gesture.kind = "two-scroll";
				}
			}

			if (gesture.kind === "pinch" && gesture.lastDist > 0) {
				const sr = elScreen.getBoundingClientRect();
				const focalX = mid.x - sr.left;
				const focalY = mid.y - sr.top;
				const prevZoom = zoom;
				zoom = clamp(zoom * (dist / gesture.lastDist), 1, 4);
				const ratio = zoom / prevZoom;
				panX = focalX - (focalX - panX) * ratio + dx;
				panY = focalY - (focalY - panY) * ratio + dy;
				applyZoomTransform();
			} else if (gesture.kind === "two-scroll") {
				emitScroll(gesture.fb, dx, dy);
			}

			gesture.lastMid = mid;
			gesture.lastDist = dist;
		}
	}

	function onTouchEnd(ev) {
		if (!gesture) return;
		ev.preventDefault();
		ev.stopImmediatePropagation();
		clearLongPress();

		const mode = getMode();
		const elapsed = Date.now() - gesture.startTime;

		if (ev.touches.length === 0) {
			if (gesture.fingers === 1) {
				if (gesture.kind === "pending" && elapsed <= TAP_MAX_MS) {
					if (mode === "trackpad") {
						sendPointer(fbCursor.x, fbCursor.y, 1);
						sendPointer(fbCursor.x, fbCursor.y, 0);
						showRippleAtFb(fbCursor.x, fbCursor.y, false);
					} else {
						const fb = clientToFb(gesture.startX, gesture.startY);
						sendPointer(fb.x, fb.y, 1);
						sendPointer(fb.x, fb.y, 0);
						showRipple(gesture.startX, gesture.startY, false);
					}
				} else if (gesture.kind === "drag" || gesture.kind === "trackpad-drag") {
					trackpadDragHeld = false;
					sendPointer(fbCursor.x, fbCursor.y, 0);
				}
			} else if (gesture.fingers === 2 && gesture.kind === "two-pending" && elapsed <= TAP_MAX_MS) {
				const fb = mode === "trackpad" ? fbCursor : gesture.fb;
				sendPointer(fb.x, fb.y, 4);
				sendPointer(fb.x, fb.y, 0);
				if (mode === "trackpad") {
					showRippleAtFb(fb.x, fb.y, true);
				} else {
					showRipple(gesture.startMid.x, gesture.startMid.y, true);
				}
			}
			gesture = null;
		}
	}

	elScreen.addEventListener("touchstart", onTouchStart, {passive: false, capture: true});
	elScreen.addEventListener("touchmove", onTouchMove, {passive: false, capture: true});
	elScreen.addEventListener("touchend", onTouchEnd, {passive: false, capture: true});
	elScreen.addEventListener("touchcancel", onTouchEnd, {passive: false, capture: true});

	return {
		resetZoom() {
			zoom = 1;
			panX = 0;
			panY = 0;
			applyZoomTransform();
		},
		getZoom() {
			return zoom;
		},
		getFbCursor() {
			return {...fbCursor};
		},
		sendButton(mask, down) {
			if (isViewOnly()) return;
			const rfb = getRfb();
			const c = getCanvas();
			if (!cursorInit && c) {
				fbCursor = {x: Math.round(c.width / 2), y: Math.round(c.height / 2)};
				cursorInit = true;
			}
			if (down) {
				rfb._mouseButtonMask |= mask;
			} else {
				rfb._mouseButtonMask &= ~mask;
			}
			RFB.messages.pointerEvent(rfb._sock, fbCursor.x, fbCursor.y, rfb._mouseButtonMask);
		},
		syncMode() {
			updateCursorEl();
		},
	};
}

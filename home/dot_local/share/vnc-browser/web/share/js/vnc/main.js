"use strict";

import RFB from "../../../core/rfb.js";
import KeyTable from "../../../core/input/keysym.js";
import {tools, $, $$$} from "../tools.js";
import {checkBrowser} from "../bb.js";
import {wm, initWindowManager} from "../wm.js";
import {Keypad} from "../keypad.js";
import {codeToKeysym, charToKeysym} from "./keymap.js";
import {TouchController} from "./touch.js";

const MOUSE_MASKS = {left: 1, middle: 2, right: 4, up: 8, down: 16};
const TOUCH_MODES = ["scroll", "trackpad", "drag"];
const TOUCH_LABELS = {scroll: "Scroll", trackpad: "Pad", drag: "Drag"};

function sleep(ms) {
	return new Promise((r) => setTimeout(r, ms));
}

export function main() {
	if (!checkBrowser("kvm/x-desktop.css", "kvm/x-mobile.css")) {
		return;
	}
	document.documentElement.classList.add(tools.browser.is_mobile ? "vnc-mobile" : "vnc-desktop");

	tools.radio.clickValue("page-ui-type-radio", tools.storage.get("page.ui.type", "auto"));
	tools.radio.setOnClick("page-ui-type-radio", function() {
		const ui = tools.radio.getValue("page-ui-type-radio");
		if (tools.storage.get("page.ui.type") !== ui) {
			tools.storage.set("page.ui.type", ui);
			window.location.href = window.location.href;
		}
	}, false);

	initWindowManager();

	let rfb = null;
	let reconnectTimer = null;
	let reconnectDelay = 1000;
	let connected = false;
	let typing = false;

	const elScreen = $("vnc-screen");
	const elStreamWin = $("stream-window");
	const elStreamBox = $("stream-box");
	const elStreamInfo = $("stream-info");
	const elStreamTitle = $("stream-window-title");
	const elPakText = $("hid-pak-text");
	const elRemoteClip = $("vnc-remote-clipboard");
	const elMobileInput = $("vnc-mobile-input");

	function setLed(id, color, title) {
		const el = $(id);
		if (!el) return;
		el.className = `led-${color}`;
		if (title) el.title = title;
	}

	function setStatus(state, detail = "") {
		connected = (state === "connected");
		elStreamBox.classList.toggle("stream-box-offline", !connected);
		const label = detail || (connected ? "Connected" : state);
		elStreamInfo.textContent = label;
		elStreamTitle.textContent = `Chrome VNC — ${label}`;

		if (connected) {
			setLed("link-led", "green", "VNC connected");
			setLed("stream-led", "green", "Stream active");
			const vo = $("vnc-viewonly-switch").checked;
			setLed("hid-keyboard-led", vo ? "yellow" : "green", vo ? "View-only" : "Keyboard active");
			setLed("hid-mouse-led", vo ? "yellow" : "green", vo ? "View-only" : "Mouse active");
		} else if (state === "connecting") {
			setLed("link-led", "yellow", "Connecting...");
			setLed("stream-led", "gray", "Stream offline");
			setLed("hid-keyboard-led", "gray", "Keyboard offline");
			setLed("hid-mouse-led", "gray", "Mouse offline");
		} else {
			setLed("link-led", "red", "Disconnected");
			setLed("stream-led", "gray", "Stream offline");
			setLed("hid-keyboard-led", "gray", "Keyboard offline");
			setLed("hid-mouse-led", "gray", "Mouse offline");
		}
	}

	function getHiDpiScale() {
		const mode = tools.radio.getValue("vnc-hidpi-mode");
		if (mode === "1") return 1;
		if (mode === "2") return 2;
		return Math.min(window.devicePixelRatio || 1, 2);
	}

	function patchRemoteResize(client) {
		client._requestRemoteResize = function() {
			clearTimeout(this._resizeTimeout);
			this._resizeTimeout = null;
			if (!this._resizeSession || this._viewOnly || !this._supportsSetDesktopSize) {
				return;
			}
			const size = this._screenSize();
			const s = getHiDpiScale();
			const w = Math.max(320, Math.floor(size.w * s));
			const h = Math.max(240, Math.floor(size.h * s));
			RFB.messages.setDesktopSize(this._sock, w, h, this._screenID, this._screenFlags);
		};
	}

	function applyViewportMode() {
		if (!rfb) return;
		const mode = tools.radio.getValue("vnc-resize-mode");
		rfb.resizeSession = (mode === "remote");
		rfb.scaleViewport = (mode === "remote" || mode === "scale");
		rfb.clipViewport = (mode === "none");
		rfb.dragViewport = (mode === "none" && $("vnc-drag-switch").checked);
	}

	function applyRfbSettings() {
		if (!rfb) return;
		applyViewportMode();
		rfb.viewOnly = $("vnc-viewonly-switch").checked;
		rfb.showDotCursor = $("vnc-dot-switch").checked;
		rfb.qualityLevel = $("vnc-quality-slider").valueAsNumber;
		rfb.compressionLevel = $("vnc-compression-slider").valueAsNumber;
		if (connected) {
			const vo = rfb.viewOnly;
			setLed("hid-keyboard-led", vo ? "yellow" : "green", vo ? "View-only" : "Keyboard active");
			setLed("hid-mouse-led", vo ? "yellow" : "green", vo ? "View-only" : "Mouse active");
		}
	}

	function wsUrl() {
		const proto = (window.location.protocol === "https:" ? "wss://" : "ws://");
		const base = window.location.pathname.replace(/[^/]*$/, "");
		return `${proto}${window.location.host}${base}websockify`;
	}

	function connect() {
		if (reconnectTimer) {
			clearTimeout(reconnectTimer);
			reconnectTimer = null;
		}
		if (rfb) {
			try { rfb.disconnect(); } catch {}
			rfb = null;
		}
		elScreen.innerHTML = "";
		setStatus("connecting", "Connecting...");

		rfb = new RFB(elScreen, wsUrl(), {shared: true});
		patchRemoteResize(rfb);
		rfb.background = "#000000";
		applyRfbSettings();

		rfb.addEventListener("connect", () => {
			reconnectDelay = 1000;
			setStatus("connected", "Connected");
			applyRfbSettings();
			updateResolution();
			touchCtrl.syncMode();
		});

		rfb.addEventListener("disconnect", (ev) => {
			const reason = ev.detail.clean ? "Disconnected" : "Connection lost";
			setStatus("disconnected", `${reason} (retrying...)`);
			scheduleReconnect();
		});

		rfb.addEventListener("desktopname", (ev) => {
			if (ev.detail.name) {
				document.title = `${ev.detail.name} — vnc-browser`;
			}
		});

		rfb.addEventListener("clipboard", (ev) => {
			const text = ev.detail.text || "";
			elRemoteClip.value = text;
		});

		new ResizeObserver(() => updateResolution()).observe(elScreen);
		new MutationObserver(() => updateResolution()).observe(elScreen, {
			subtree: true,
			attributes: true,
			attributeFilter: ["width", "height"],
		});
	}

	function updateResolution() {
		const canvas = elScreen.querySelector("canvas");
		if (connected && canvas && canvas.width > 0) {
			const s = getHiDpiScale();
			setStatus("connected", `${canvas.width}x${canvas.height}${s > 1 ? ` (${s}x)` : ""}`);
		}
	}

	function scheduleReconnect() {
		if (reconnectTimer) return;
		reconnectTimer = setTimeout(() => {
			reconnectTimer = null;
			connect();
		}, reconnectDelay);
		reconnectDelay = Math.min(reconnectDelay * 2, 5000);
	}

	// ---- Bind System UI settings ----
	tools.config.bindSimpleSwitch($("page-full-tab-stream-switch"), "vnc.full_tab", "", true);
	if ($("page-full-tab-stream-switch").checked) {
		wm.setFullTabWindow(elStreamWin, true);
	}

	const savedResize = tools.storage.get("vnc.resize_mode", "remote");
	tools.radio.clickValue("vnc-resize-mode", savedResize);
	tools.radio.setOnClick("vnc-resize-mode", () => {
		tools.storage.set("vnc.resize_mode", tools.radio.getValue("vnc-resize-mode"));
		applyViewportMode();
	}, false);

	const savedHiDpi = tools.storage.get("vnc.hidpi_mode", "2");
	tools.radio.clickValue("vnc-hidpi-mode", savedHiDpi);
	tools.radio.setOnClick("vnc-hidpi-mode", () => {
		tools.storage.set("vnc.hidpi_mode", tools.radio.getValue("vnc-hidpi-mode"));
		if (rfb) rfb._requestRemoteResize();
		updateResolution();
	}, false);

	if (window.visualViewport) {
		window.visualViewport.addEventListener("resize", () => {
			if (rfb && rfb.resizeSession) {
				rfb._requestRemoteResize();
			}
		});
	}

	tools.config.bindSimpleSwitch($("vnc-viewonly-switch"), "vnc.viewonly", "", false, applyRfbSettings);
	tools.config.bindSimpleSwitch($("vnc-dot-switch"), "vnc.dot_cursor", "", false, applyRfbSettings);
	tools.config.bindSimpleSwitch($("vnc-drag-switch"), "vnc.drag_viewport", "", false, applyViewportMode);

	tools.storage.bindSimpleSlider($("vnc-quality-slider"), "vnc.quality", 0, 9, 1, 8, (v) => {
		$("vnc-quality-value").innerText = v;
		if (rfb) rfb.qualityLevel = v;
	});
	tools.storage.bindSimpleSlider($("vnc-compression-slider"), "vnc.compression", 0, 9, 1, 2, (v) => {
		$("vnc-compression-value").innerText = v;
		if (rfb) rfb.compressionLevel = v;
	});

	tools.el.setOnClick($("vnc-reconnect-button"), () => {
		reconnectDelay = 1000;
		connect();
	});

	tools.el.setOnClick($("stream-screenshot-button"), () => {
		const canvas = elScreen.querySelector("canvas");
		if (!canvas) return;
		const a = document.createElement("a");
		a.href = canvas.toDataURL("image/png");
		a.download = `vnc-browser-${new Date().toISOString().replace(/[:.]/g, "-")}.png`;
		a.click();
	});

	// ---- OSD Keyboard (PiKVM Keypad -> noVNC RFB) ----
	const kbKeypad = new Keypad($("keyboard-window"), (code, state) => {
		if (!rfb || !connected) return;
		const shifted = kbKeypad.isCodeActive("ShiftLeft") || kbKeypad.isCodeActive("ShiftRight");
		const keysym = codeToKeysym(code, shifted);
		if (keysym) {
			rfb.sendKey(keysym, code, state);
		}
	});

	// ---- Touch Controller (Scroll / Trackpad / Drag + Local Pinch-Zoom + Tap Ripples) ----
	const elTouchBtn = $("vnc-touch-mode-button");
	const elZoomResetBtn = $("vnc-zoom-reset-button");
	const elMouseWin = $("mouse-window");
	const elCollapseBtn = $("mouse-window-collapse-button");

	const touchCtrl = TouchController({
		elScreen,
		getRfb: () => rfb,
		isConnected: () => connected,
		getMode: () => tools.radio.getValue("vnc-touch-mode") || "scroll",
		onZoomChange: (z) => {
			const zoomed = z > 1.02;
			elZoomResetBtn.classList.toggle("hidden", !zoomed);
			if (zoomed) {
				elZoomResetBtn.textContent = `${z.toFixed(1)}x \u2715`;
			}
		},
	});

	function setTouchMode(mode) {
		if (!TOUCH_MODES.includes(mode)) mode = "scroll";
		tools.storage.set("vnc.touch_mode", mode);
		tools.radio.clickValue("vnc-touch-mode", mode);
		elTouchBtn.textContent = TOUCH_LABELS[mode];
		touchCtrl.syncMode();
	}

	setTouchMode(tools.storage.get("vnc.touch_mode", "scroll"));
	tools.radio.setOnClick("vnc-touch-mode", () => {
		setTouchMode(tools.radio.getValue("vnc-touch-mode"));
	}, false);
	tools.el.setOnClick(elTouchBtn, () => {
		const cur = tools.radio.getValue("vnc-touch-mode") || "scroll";
		setTouchMode(TOUCH_MODES[(TOUCH_MODES.indexOf(cur) + 1) % TOUCH_MODES.length]);
	});
	tools.el.setOnClick(elZoomResetBtn, () => touchCtrl.resetZoom());

	function setDockCollapsed(collapsed) {
		tools.storage.set("vnc.dock_collapsed", collapsed ? "1" : "0");
		elMouseWin.classList.toggle("vnc-dock-collapsed", collapsed);
		elCollapseBtn.innerHTML = collapsed ? "&#9652;" : "&#9662;";
	}
	if (tools.browser.is_mobile) {
		setDockCollapsed(tools.storage.get("vnc.dock_collapsed", "1") === "1");
	}
	tools.el.setOnClick(elCollapseBtn, () => {
		setDockCollapsed(!elMouseWin.classList.contains("vnc-dock-collapsed"));
	});

	// ---- OSD Mouse (PiKVM Keypad -> noVNC RFB pointer button) ----
	const mouseKeypad = new Keypad($("mouse-buttons"), (btn, state) => {
		if (!rfb || !connected) return;
		const mask = MOUSE_MASKS[btn];
		if (!mask) return;
		if (tools.browser.is_mobile) {
			touchCtrl.sendButton(mask, state);
		} else {
			const pos = rfb._mousePos || {x: 0, y: 0};
			rfb._handleMouseButton(pos.x, pos.y, state, mask);
		}
	});

	tools.el.setOnClick($("hid-reset-button"), () => {
		kbKeypad.releaseAll();
		mouseKeypad.releaseAll();
	});

	tools.el.setOnClick($("mouse-window-keyboard-button"), () => {
		const elKb = $("keyboard-window");
		if (tools.hidden.isVisible(elKb)) {
			wm.closeWindow(elKb);
		} else {
			wm.showWindow(elKb);
		}
	});

	// ---- Browser Shortcuts ----
	for (const el of $$$("[data-vnc-shortcut]")) {
		tools.el.setOnClick(el, async () => {
			if (!rfb || !connected) return;
			const codes = el.getAttribute("data-vnc-shortcut").split(/\s+/).filter(Boolean);
			const shifted = codes.includes("ShiftLeft") || codes.includes("ShiftRight");
			for (const c of codes) {
				rfb.sendKey(codeToKeysym(c, shifted && !c.startsWith("Shift")), c, true);
			}
			await sleep(25);
			for (const c of [...codes].reverse()) {
				rfb.sendKey(codeToKeysym(c, shifted && !c.startsWith("Shift")), c, false);
			}
			rfb.focus();
		});
	}

	// ---- Text / Paste as Keys & Clipboard ----
	tools.config.bindSimpleSwitch($("hid-pak-secure-switch"), "vnc.pak.secure", "", false, (v) => {
		elPakText.style.setProperty("-webkit-text-security", v ? "disc" : "none");
	});
	tools.storage.bindSimpleSlider($("hid-pak-delay-slider"), "vnc.pak.delay", 0, 100, 5, 10, (v) => {
		$("hid-pak-delay-value").innerText = `${v} ms`;
	});

	async function typeText(text) {
		if (!rfb || !connected || !text || typing) return;
		typing = true;
		const delay = $("hid-pak-delay-slider").valueAsNumber;
		try {
			for (const ch of text) {
				if (!connected) break;
				const ks = charToKeysym(ch);
				if (ks) {
					rfb.sendKey(ks, null, true);
					rfb.sendKey(ks, null, false);
				}
				if (delay > 0) await sleep(delay);
			}
		} finally {
			typing = false;
		}
	}

	async function sendCtrlV() {
		if (!rfb || !connected) return;
		rfb.sendKey(KeyTable.XK_Control_L, "ControlLeft", true);
		rfb.sendKey("v".charCodeAt(0), "KeyV", true);
		await sleep(25);
		rfb.sendKey("v".charCodeAt(0), "KeyV", false);
		rfb.sendKey(KeyTable.XK_Control_L, "ControlLeft", false);
	}

	tools.el.setOnClick($("hid-pak-button"), async () => {
		const text = elPakText.value;
		if (!text) return;
		elPakText.value = "";
		await typeText(text);
		rfb?.focus();
	});

	tools.el.setOnClick($("vnc-clip-paste-button"), async () => {
		const text = elPakText.value;
		if (!text || !rfb || !connected) return;
		rfb.clipboardPasteFrom(text);
		elPakText.value = "";
		await sleep(80);
		await sendCtrlV();
		rfb.focus();
	});

	tools.el.setOnClick($("vnc-clip-push-button"), () => {
		const text = elPakText.value;
		if (!text || !rfb || !connected) return;
		rfb.clipboardPasteFrom(text);
		elPakText.value = "";
		rfb.focus();
	});

	tools.el.setOnClick($("vnc-clip-from-local-button"), async () => {
		if (!navigator.clipboard?.readText) {
			wm.error("Browser clipboard read requires HTTPS and permission.");
			return;
		}
		try {
			const text = await navigator.clipboard.readText();
			if (text && rfb && connected) {
				rfb.clipboardPasteFrom(text);
				await sleep(80);
				await sendCtrlV();
				rfb.focus();
			}
		} catch (ex) {
			wm.error("Clipboard read denied", String(ex));
		}
	});

	tools.el.setOnClick($("vnc-clip-copy-remote-button"), async () => {
		const text = elRemoteClip.value;
		if (!text) return;
		try {
			await navigator.clipboard.writeText(text);
		} catch {
			elRemoteClip.select();
			document.execCommand("copy");
		}
	});

	elPakText.addEventListener("keydown", (ev) => {
		if (ev.ctrlKey && ev.key === "Enter") {
			ev.preventDefault();
			wm.click($("hid-pak-button"));
		}
	});

	// ---- Native Mobile Keyboard (allows phone IME + password-manager autofill) ----
	let composing = false;
	function focusMobileInput() {
		elMobileInput.value = "";
		elMobileInput.focus({preventScroll: true});
	}
	for (const el of $$$("[data-vnc-mobile-kb]")) {
		tools.el.setOnClick(el, focusMobileInput);
	}
	elMobileInput.addEventListener("compositionstart", () => { composing = true; });
	elMobileInput.addEventListener("compositionend", () => {
		composing = false;
		const val = elMobileInput.value;
		elMobileInput.value = "";
		if (val) typeText(val);
	});
	elMobileInput.addEventListener("input", (ev) => {
		if (composing || ev.isComposing) return;
		const val = elMobileInput.value;
		elMobileInput.value = "";
		if (val) typeText(val);
	});
	elMobileInput.addEventListener("keydown", (ev) => {
		if (!rfb || !connected) return;
		if (ev.key === "Backspace") {
			ev.preventDefault();
			rfb.sendKey(KeyTable.XK_BackSpace, "Backspace");
		} else if (ev.key === "Enter") {
			ev.preventDefault();
			rfb.sendKey(KeyTable.XK_Return, "Enter");
		} else if (ev.key === "Tab") {
			ev.preventDefault();
			rfb.sendKey(KeyTable.XK_Tab, "Tab");
		}
	});

	// ---- Keep RFB focus clean when interacting with navbar menus / textareas ----
	document.addEventListener("focusin", (ev) => {
		const tag = ev.target?.tagName;
		if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") {
			rfb?.blur();
		}
	});

	elScreen.addEventListener("pointerdown", () => {
		if (document.querySelector(".menu-button-pressed")) {
			wm.showWindow(elStreamWin);
		}
		if (document.activeElement && document.activeElement !== elScreen) {
			document.activeElement.blur?.();
		}
		rfb?.focus();
	}, true);

	wm.showWindow(elStreamWin);
	if (tools.browser.is_mobile) {
		wm.showWindow($("mouse-window"));
	}

	connect();
}

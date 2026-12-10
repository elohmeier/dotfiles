"use strict";

import KeyTable from "../../../core/input/keysym.js";
import KeysymDef from "../../../core/input/keysymdef.js";

const SHIFTED_DIGITS = [")", "!", "@", "#", "$", "%", "^", "&", "*", "("];

const PUNCTUATION = {
	Backquote: ["`", "~"],
	Minus: ["-", "_"],
	Equal: ["=", "+"],
	BracketLeft: ["[", "{"],
	BracketRight: ["]", "}"],
	Backslash: ["\\", "|"],
	IntlBackslash: ["\\", "|"],
	IntlYen: ["¥", "_"],
	IntlRo: ["\\", "_"],
	Semicolon: [";", ":"],
	Quote: ["'", '"'],
	Comma: [",", "<"],
	Period: [".", ">"],
	Slash: ["/", "?"],
};

const SPECIAL = {
	Escape: KeyTable.XK_Escape,
	Tab: KeyTable.XK_Tab,
	Enter: KeyTable.XK_Return,
	Backspace: KeyTable.XK_BackSpace,
	Space: KeyTable.XK_space,
	CapsLock: KeyTable.XK_Caps_Lock,
	NumLock: KeyTable.XK_Num_Lock,
	ScrollLock: KeyTable.XK_Scroll_Lock,
	ShiftLeft: KeyTable.XK_Shift_L,
	ShiftRight: KeyTable.XK_Shift_R,
	ControlLeft: KeyTable.XK_Control_L,
	ControlRight: KeyTable.XK_Control_R,
	AltLeft: KeyTable.XK_Alt_L,
	AltRight: KeyTable.XK_Alt_R,
	MetaLeft: KeyTable.XK_Super_L,
	MetaRight: KeyTable.XK_Super_R,
	ContextMenu: KeyTable.XK_Menu,
	Insert: KeyTable.XK_Insert,
	Delete: KeyTable.XK_Delete,
	Home: KeyTable.XK_Home,
	End: KeyTable.XK_End,
	PageUp: KeyTable.XK_Page_Up,
	PageDown: KeyTable.XK_Page_Down,
	ArrowUp: KeyTable.XK_Up,
	ArrowDown: KeyTable.XK_Down,
	ArrowLeft: KeyTable.XK_Left,
	ArrowRight: KeyTable.XK_Right,
	PrintScreen: KeyTable.XK_Print,
	Pause: KeyTable.XK_Pause,
	Power: KeyTable.XK_PowerOff || 0x1008ff2a,
	KanaMode: KeyTable.XK_Hiragana_Katakana,
	Convert: KeyTable.XK_Henkan,
	NonConvert: KeyTable.XK_Muhenkan,
	F1: KeyTable.XK_F1,
	F2: KeyTable.XK_F2,
	F3: KeyTable.XK_F3,
	F4: KeyTable.XK_F4,
	F5: KeyTable.XK_F5,
	F6: KeyTable.XK_F6,
	F7: KeyTable.XK_F7,
	F8: KeyTable.XK_F8,
	F9: KeyTable.XK_F9,
	F10: KeyTable.XK_F10,
	F11: KeyTable.XK_F11,
	F12: KeyTable.XK_F12,
	Numpad0: KeyTable.XK_KP_0,
	Numpad1: KeyTable.XK_KP_1,
	Numpad2: KeyTable.XK_KP_2,
	Numpad3: KeyTable.XK_KP_3,
	Numpad4: KeyTable.XK_KP_4,
	Numpad5: KeyTable.XK_KP_5,
	Numpad6: KeyTable.XK_KP_6,
	Numpad7: KeyTable.XK_KP_7,
	Numpad8: KeyTable.XK_KP_8,
	Numpad9: KeyTable.XK_KP_9,
	NumpadDecimal: KeyTable.XK_KP_Decimal,
	NumpadDivide: KeyTable.XK_KP_Divide,
	NumpadMultiply: KeyTable.XK_KP_Multiply,
	NumpadSubtract: KeyTable.XK_KP_Subtract,
	NumpadAdd: KeyTable.XK_KP_Add,
	NumpadEnter: KeyTable.XK_KP_Enter,
};

export function codeToKeysym(code, shifted = false) {
	if (code in SPECIAL) {
		return SPECIAL[code];
	}
	if (/^Key[A-Z]$/.test(code)) {
		const ch = shifted ? code[3] : code[3].toLowerCase();
		return ch.charCodeAt(0);
	}
	if (/^Digit[0-9]$/.test(code)) {
		const idx = code.charCodeAt(5) - 48;
		return (shifted ? SHIFTED_DIGITS[idx] : code[5]).charCodeAt(0);
	}
	if (code in PUNCTUATION) {
		return KeysymDef.lookup(PUNCTUATION[code][shifted ? 1 : 0].codePointAt(0));
	}
	return 0;
}

export function charToKeysym(ch) {
	if (ch === "\n" || ch === "\r") {
		return KeyTable.XK_Return;
	}
	if (ch === "\t") {
		return KeyTable.XK_Tab;
	}
	return KeysymDef.lookup(ch.codePointAt(0));
}

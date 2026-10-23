// Synthesizes the live-assist hotkeys as real HID-level key events (what a keyboard would send), with control+option
// held through flagsChanged events so NSEvent.modifierFlags agrees while a key is held.
//   keys tap <keycode>     ⌃⌥ + key, press and release
//   keys down <keycode>    ⌃⌥ down, then key down (hold)
//   keys up <keycode>      key up, then ⌃⌥ up
//   keys hold <keycode>    ⌃⌥ + key down, then wait for a line (or EOF) on stdin, then release. Use this for a hold:
//                          macOS drops the synthesized modifier state when the posting process exits, so a `down`
//                          from a process that exits leaves NSEvent.modifierFlags empty while the key is "held".
// Key codes: down 125, up 126, left 123, right 124, F 3, space 49.
import CoreGraphics
import Foundation

let src = CGEventSource(stateID: .hidSystemState)
let ctrl: CGKeyCode = 59, opt: CGKeyCode = 58

func post(_ key: CGKeyCode, _ down: Bool, _ flags: CGEventFlags, modifier: Bool = false) {
  guard let e = CGEvent(keyboardEventSource: src, virtualKey: key, keyDown: down) else { return }
  if modifier { e.type = .flagsChanged }
  e.flags = flags
  e.post(tap: .cghidEventTap)
  usleep(15000)
}

func mods(_ down: Bool) {
  if down {
    post(ctrl, true, [.maskControl], modifier: true)
    post(opt, true, [.maskControl, .maskAlternate], modifier: true)
  } else {
    post(opt, false, [.maskControl], modifier: true)
    post(ctrl, false, [], modifier: true)
  }
}

let a = CommandLine.arguments
guard a.count == 3, let kc = CGKeyCode(a[2]) else {
  FileHandle.standardError.write("usage: keys tap|down|up <keycode>\n".data(using: .utf8)!)
  exit(2)
}
// Arrow keys carry the numeric-pad and fn flags on a real keyboard; without them the system hotkey match fails.
let both: CGEventFlags = (123...126).contains(Int(kc)) ? [.maskControl, .maskAlternate, .maskNumericPad, .maskSecondaryFn]
                                                          : [.maskControl, .maskAlternate]
switch a[1] {
case "tap": mods(true); post(kc, true, both); usleep(40000); post(kc, false, both); mods(false)
case "down": mods(true); post(kc, true, both)
case "up": post(kc, false, both); mods(false)
case "hold":
  mods(true); post(kc, true, both)
  _ = readLine()
  post(kc, false, both); mods(false)
default: exit(2)
}

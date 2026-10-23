// speaker: plays "our" voice through the Mac's speakers for the e2e echo-cancellation checks, from one long-lived
// process whose pid the recorder leaves out of the system-audio tap (tap_exclude_pids). So the phrase reaches the real
// mic acoustically, like Nate talking, but is neither "Them" nor part of the echo reference.
//
//   speaker            prints "ready <pid>", then for each stdin line <path to a 48 kHz mono audio file> plays it and
//                      prints "done <start> <end>" (epoch seconds); EOF exits.
// The engine runs (silence) from the start, so the process has a Core Audio process object before the tap is made.
import AVFoundation
import Foundation

let engine = AVAudioEngine()
let player = AVAudioPlayerNode()
let fmt = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 1)!
engine.attach(player)
engine.connect(player, to: engine.mainMixerNode, format: fmt)
do { try engine.start() } catch { print("error engine: \(error)"); exit(1) }
player.play()
print("ready \(getpid())")
fflush(stdout)
while let line = readLine() {
    let path = line.trimmingCharacters(in: .whitespaces)
    if path.isEmpty { continue }
    guard let file = try? AVAudioFile(forReading: URL(fileURLWithPath: path)),
          let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(file.length)) else {
        print("error \(path)"); fflush(stdout); continue
    }
    do { try file.read(into: buf) } catch { print("error \(error)"); fflush(stdout); continue }
    let done = DispatchSemaphore(value: 0)
    let t0 = Date().timeIntervalSince1970
    player.scheduleBuffer(buf, at: nil, options: [], completionCallbackType: .dataPlayedBack) { _ in done.signal() }
    done.wait()
    print(String(format: "done %.3f %.3f", t0, Date().timeIntervalSince1970))
    fflush(stdout)
}

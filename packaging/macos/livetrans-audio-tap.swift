// Native macOS 14.2+ Core Audio Process Tap helper for LiveTrans.
//
// Captures system-wide playback audio or a single application's audio via
// AudioHardwareCreateProcessTap (no virtual soundcard and no Screen Recording
// permission required — only the System Audio Capture permission), downmixes
// to mono float32 at 16 kHz, and streams raw little-endian PCM frames to stdout.
//
// Build on macOS 14.2+ (Xcode Command Line Tools):
//   swiftc -O -parse-as-library packaging/macos/livetrans-audio-tap.swift \
//       -framework CoreAudio -framework AudioToolbox -framework Foundation -framework AppKit \
//       -o packaging/macos/bin/livetrans-audio-tap

import AppKit
import AudioToolbox
import CoreAudio
import Foundation

@available(macOS 14.2, *)
private final class AudioTapRunner {
    private var tapID: AudioObjectID = kAudioObjectUnknown
    private var aggregateDeviceID: AudioObjectID = kAudioObjectUnknown
    private var ioProcID: AudioDeviceIOProcID?
    private let targetRate: Double
    private let targetChannels: Int
    private let targetPID: pid_t?
    private let targetAppQuery: String?

    init(sampleRate: Double, channels: Int, pid: pid_t?, appQuery: String?) {
        self.targetRate = sampleRate
        self.targetChannels = channels
        self.targetPID = pid
        self.targetAppQuery = appQuery
    }

    private func emitStderr(_ msg: String) {
        if let data = (msg + "\n").data(using: .utf8) {
            FileHandle.standardError.write(data)
        }
    }

    private func resolveTargetPID() -> pid_t? {
        if let pid = targetPID {
            return pid
        }
        guard let query = targetAppQuery?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
              !query.isEmpty else {
            return nil
        }
        for app in NSWorkspace.shared.runningApplications {
            let name = (app.localizedName ?? "").lowercased()
            let bundle = (app.bundleIdentifier ?? "").lowercased()
            if name == query || bundle == query {
                return app.processIdentifier
            }
        }
        for app in NSWorkspace.shared.runningApplications {
            let name = (app.localizedName ?? "").lowercased()
            let bundle = (app.bundleIdentifier ?? "").lowercased()
            if name.contains(query) || (!bundle.isEmpty && bundle.contains(query)) {
                return app.processIdentifier
            }
        }
        return nil
    }

    private func translatePIDToAudioObject(_ pid: pid_t) -> AudioObjectID? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var pidVal = pid
        var processObj: AudioObjectID = kAudioObjectUnknown
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        let status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            UInt32(MemoryLayout<pid_t>.size),
            &pidVal,
            &size,
            &processObj
        )
        guard status == noErr, processObj != kAudioObjectUnknown else {
            return nil
        }
        return processObj
    }

    private func defaultOutputDeviceUID() throws -> String {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultSystemOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var deviceID: AudioObjectID = kAudioObjectUnknown
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        let status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size,
            &deviceID
        )
        guard status == noErr, deviceID != kAudioObjectUnknown else {
            throw NSError(domain: "LiveTransTap", code: Int(status),
                          userInfo: [NSLocalizedDescriptionKey: "Failed to query default output device"])
        }
        var uidAddress = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyDeviceUID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var uid: CFString = "" as CFString
        var uidSize = UInt32(MemoryLayout<CFString>.size)
        let uidStatus = AudioObjectGetPropertyData(deviceID, &uidAddress, 0, nil, &uidSize, &uid)
        guard uidStatus == noErr else {
            throw NSError(domain: "LiveTransTap", code: Int(uidStatus),
                          userInfo: [NSLocalizedDescriptionKey: "Failed to query output device UID"])
        }
        return uid as String
    }

    func start() throws {
        let tapDesc: CATapDescription
        if targetPID != nil || targetAppQuery != nil {
            guard let pid = resolveTargetPID(),
                  let procObj = translatePIDToAudioObject(pid) else {
                throw NSError(domain: "LiveTransTap", code: -1,
                              userInfo: [NSLocalizedDescriptionKey: "Target application audio object not found"])
            }
            tapDesc = CATapDescription(stereoMixdownOfProcesses: [procObj])
        } else {
            let myPID = getpid()
            var excluded: [AudioObjectID] = []
            if let selfObj = translatePIDToAudioObject(myPID) {
                excluded.append(selfObj)
            }
            tapDesc = CATapDescription(stereoGlobalTapButExcludeProcesses: excluded)
        }
        tapDesc.name = "LiveTrans Audio Tap"
        tapDesc.isPrivate = true
        tapDesc.muteBehavior = .unmuted

        var createdTap: AudioObjectID = kAudioObjectUnknown
        let tapStatus = AudioHardwareCreateProcessTap(tapDesc, &createdTap)
        guard tapStatus == noErr, createdTap != kAudioObjectUnknown else {
            throw NSError(domain: "LiveTransTap", code: Int(tapStatus),
                          userInfo: [NSLocalizedDescriptionKey: "AudioHardwareCreateProcessTap failed (\(tapStatus))"])
        }
        self.tapID = createdTap

        // Query tap UUID & native stream format.
        var tapFormatAddr = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var asbd = AudioStreamBasicDescription()
        var asbdSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        _ = AudioObjectGetPropertyData(tapID, &tapFormatAddr, 0, nil, &asbdSize, &asbd)
        let srcRate = asbd.mSampleRate > 0 ? asbd.mSampleRate : 48000.0
        let srcChannels = max(1, Int(asbd.mChannelsPerFrame))

        let outputUID = try defaultOutputDeviceUID()
        let aggUID = "com.livetrans.tap.\(UUID().uuidString)"
        let aggDesc: [String: Any] = [
            kAudioAggregateDeviceNameKey as String: "LiveTrans Tap Aggregate",
            kAudioAggregateDeviceUIDKey as String: aggUID,
            kAudioAggregateDeviceMainSubDeviceKey as String: outputUID,
            kAudioAggregateDeviceIsPrivateKey as String: true,
            kAudioAggregateDeviceIsStackedKey as String: false,
            kAudioAggregateDeviceTapAutoStartKey as String: true,
            kAudioAggregateDeviceSubDeviceListKey as String: [
                [kAudioSubDeviceUIDKey as String: outputUID]
            ],
            kAudioAggregateDeviceTapListKey as String: [
                [
                    kAudioSubTapDriftCompensationKey as String: true,
                    kAudioSubTapUIDKey as String: tapDesc.uuid.uuidString,
                ]
            ],
        ]

        var aggID: AudioObjectID = kAudioObjectUnknown
        let aggStatus = AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID)
        guard aggStatus == noErr, aggID != kAudioObjectUnknown else {
            throw NSError(domain: "LiveTransTap", code: Int(aggStatus),
                          userInfo: [NSLocalizedDescriptionKey: "AudioHardwareCreateAggregateDevice failed (\(aggStatus))"])
        }
        self.aggregateDeviceID = aggID

        let outRate = self.targetRate
        let queue = DispatchQueue(label: "com.livetrans.tap.io", qos: .userInteractive)
        var procID: AudioDeviceIOProcID?
        let ioStatus = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, queue) {
            _, inInputData, _, _, _ in
            let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inInputData))
            guard let first = buffers.first, let mData = first.mData, first.mDataByteSize > 0 else {
                return
            }
            let sampleCount = Int(first.mDataByteSize) / MemoryLayout<Float32>.size
            guard sampleCount > 0 else { return }
            let rawPtr = mData.bindMemory(to: Float32.self, capacity: sampleCount)
            let frames = max(1, sampleCount / srcChannels)
            var mono = [Float32](repeating: 0, count: frames)
            if srcChannels == 1 {
                for i in 0..<frames {
                    mono[i] = rawPtr[i]
                }
            } else {
                let inv = Float32(1.0 / Double(srcChannels))
                for i in 0..<frames {
                    var sum: Float32 = 0
                    let base = i * srcChannels
                    for c in 0..<srcChannels {
                        sum += rawPtr[base + c]
                    }
                    mono[i] = sum * inv
                }
            }
            let outputSamples: [Float32]
            if abs(srcRate - outRate) < 1.0 {
                outputSamples = mono
            } else {
                let outCount = max(1, Int((Double(frames) * outRate / srcRate).rounded()))
                var resampled = [Float32](repeating: 0, count: outCount)
                let scale = Double(frames) / Double(outCount)
                for i in 0..<outCount {
                    let pos = Double(i) * scale
                    let idx = min(frames - 1, Int(pos))
                    let nextIdx = min(frames - 1, idx + 1)
                    let frac = Float32(pos - Double(idx))
                    resampled[i] = mono[idx] + (mono[nextIdx] - mono[idx]) * frac
                }
                outputSamples = resampled
            }
            outputSamples.withUnsafeBytes { bytes in
                FileHandle.standardOutput.write(Data(bytes))
            }
        }
        guard ioStatus == noErr, let validProcID = procID else {
            throw NSError(domain: "LiveTransTap", code: Int(ioStatus),
                          userInfo: [NSLocalizedDescriptionKey: "AudioDeviceCreateIOProcIDWithBlock failed (\(ioStatus))"])
        }
        self.ioProcID = validProcID

        let startStatus = AudioDeviceStart(aggID, validProcID)
        guard startStatus == noErr else {
            throw NSError(domain: "LiveTransTap", code: Int(startStatus),
                          userInfo: [NSLocalizedDescriptionKey: "AudioDeviceStart failed (\(startStatus))"])
        }
        emitStderr("READY rate=\(Int(outRate)) channels=\(targetChannels)")
    }

    func stop() {
        if let procID = ioProcID, aggregateDeviceID != kAudioObjectUnknown {
            _ = AudioDeviceStop(aggregateDeviceID, procID)
            _ = AudioDeviceDestroyIOProcID(aggregateDeviceID, procID)
            self.ioProcID = nil
        }
        if aggregateDeviceID != kAudioObjectUnknown {
            _ = AudioHardwareDestroyAggregateDevice(aggregateDeviceID)
            self.aggregateDeviceID = kAudioObjectUnknown
        }
        if tapID != kAudioObjectUnknown {
            _ = AudioHardwareDestroyProcessTap(tapID)
            self.tapID = kAudioObjectUnknown
        }
    }
}

@main
struct LiveTransAudioTapMain {
    static func main() {
        guard #available(macOS 14.2, *) else {
            FileHandle.standardError.write(Data("ERROR: requires macOS 14.2 or newer\n".utf8))
            exit(2)
        }
        var sampleRate = 16000.0
        var channels = 1
        var pid: pid_t?
        var appQuery: String?

        let args = CommandLine.arguments
        var i = 1
        while i < args.count {
            switch args[i] {
            case "--sample-rate":
                if i + 1 < args.count, let v = Double(args[i + 1]) {
                    sampleRate = v
                    i += 1
                }
            case "--channels":
                if i + 1 < args.count, let v = Int(args[i + 1]) {
                    channels = max(1, v)
                    i += 1
                }
            case "--pid":
                if i + 1 < args.count, let v = Int32(args[i + 1]) {
                    pid = pid_t(v)
                    i += 1
                }
            case "--app":
                if i + 1 < args.count {
                    appQuery = args[i + 1]
                    i += 1
                }
            default:
                break
            }
            i += 1
        }

        let runner = AudioTapRunner(
            sampleRate: sampleRate,
            channels: channels,
            pid: pid,
            appQuery: appQuery
        )

        signal(SIGTERM, SIG_IGN)
        signal(SIGINT, SIG_IGN)
        let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        let intSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
        let shutdown: () -> Void = {
            runner.stop()
            exit(0)
        }
        termSource.setEventHandler(handler: shutdown)
        intSource.setEventHandler(handler: shutdown)
        termSource.resume()
        intSource.resume()

        do {
            try runner.start()
            dispatchMain()
        } catch {
            runner.stop()
            FileHandle.standardError.write(Data("ERROR: \(error.localizedDescription)\n".utf8))
            exit(1)
        }
    }
}

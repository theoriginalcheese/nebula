import Foundation

enum StudioFormat {
    static func count(_ n: Int, _ thing: String) -> String { "\(n) \(thing)\(n == 1 ? "" : "s")" }

    static func bytes(_ value: Int64?) -> String {
        // nil is unknown (an em dash); zero bytes is a real, known "0 MB".
        guard let value, value >= 0 else { return "—" }
        if value == 0 { return "0 MB" }
        let mb = Double(value) / 1_000_000
        if mb < 1000 {
            if mb < 10 { return String(format: "%.1f MB", mb) }
            return String(format: "%.0f MB", mb.rounded())
        }
        let gb = Double(value) / 1_000_000_000
        if gb >= 1000 { return String(format: "%.1f TB", gb / 1000) }
        if gb < 10 { return String(format: "%.1f GB", gb) }
        return String(format: "%.0f GB", gb.rounded())
    }

    static func clock(_ seconds: TimeInterval) -> String {
        let whole = max(0, Int(seconds.rounded(.down)))
        return String(format: "%02d:%02d:%02d", whole / 3600, (whole / 60) % 60, whole % 60)
    }

    /// The clock as the window writes it: 1:24:08, or 24:08 in the first hour.
    static func ticking(_ seconds: TimeInterval) -> String {
        let whole = max(0, Int(seconds.rounded(.down)))
        let tail = String(format: "%02d:%02d", (whole / 60) % 60, whole % 60)
        return whole >= 3600 ? "\(whole / 3600):\(tail)" : tail
    }

    static func spoken(_ seconds: TimeInterval) -> String {
        let whole = max(0, Int(seconds.rounded(.down)))
        return "\(whole / 3600) hours \((whole / 60) % 60) minutes \(whole % 60) seconds"
    }

    static func time(_ date: Date) -> String {
        date.formatted(date: .omitted, time: .shortened)
    }

    static func dayAndTime(_ date: Date, now: Date) -> String {
        if Calendar.current.isDate(date, inSameDayAs: now) {
            return "Today, \(time(date))"
        }
        // The year only once it is another one.
        guard Calendar.current.isDate(date, equalTo: now, toGranularity: .year) else {
            return date.formatted(date: .abbreviated, time: .omitted)
        }
        return "\(date.formatted(.dateTime.day().month(.abbreviated))), \(time(date))"
    }

    static func relative(_ date: Date, now: Date) -> String {
        let delta = now.timeIntervalSince(date)
        if delta < 60 { return "\(max(0, Int(delta))) s ago" }
        if delta < 3600 { return "\(Int(delta / 60)) m ago" }
        if delta < 86_400 { return "\(Int(delta / 3600)) h ago" }
        return time(date)
    }

    static func remaining(_ seconds: Double?) -> String? {
        guard let seconds, seconds.isFinite, seconds > 0 else { return nil }
        if seconds >= 86_400 {
            return "≈ \(max(1, Int((seconds / 86_400).rounded()))) days"
        }
        return "≈ \(max(1, Int((seconds / 3600).rounded()))) h"
    }

    static func hours(_ seconds: Double) -> String {
        let minutes = max(0, Int((seconds / 60).rounded()))
        return minutes < 60 ? "\(minutes)m" : minutes % 60 == 0 ? "\(minutes / 60)h" : "\(minutes / 60)h\u{00A0}\(minutes % 60)m"
    }

    static func length(_ seconds: Double) -> String {
        let whole = max(0, Int(seconds.rounded(.down)))
        return whole >= 3600 ? clock(seconds) : String(format: "%d:%02d", whole / 60, whole % 60)
    }
}

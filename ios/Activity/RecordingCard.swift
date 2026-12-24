import ActivityKit
import SwiftUI
import WidgetKit

/// The recording on the lock screen and in the Dynamic Island. Pause and Save
/// replay act without opening the app. Stop opens it and asks first, because a
/// stopped recording can't be picked up again.
struct RecordingCard: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: RecordingActivity.self) { context in
            lockCard(context)
                .activityBackgroundTint(Theme.lock)
                .activitySystemActionForegroundColor(Theme.ink)
                .widgetURL(URL(string: "nebula://now"))
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    HStack(spacing: 7) {
                        NebulaMark(size: 22)
                        Text(context.state.game)
                            .font(Theme.TypeScale.controlSemibold)
                            .foregroundStyle(Theme.ink)
                            .lineLimit(1)
                    }
                }
                DynamicIslandExpandedRegion(.trailing) {
                    clock(context)
                        .font(Theme.TypeScale.cardTitle)
                        .multilineTextAlignment(.trailing)
                        .frame(maxWidth: 92)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 10) {
                        detail(context)
                        buttons(context)
                    }
                    .padding(.top, 2)
                }
            } compactLeading: {
                dot(context, 9).padding(.leading, 3)
            } compactTrailing: {
                clock(context)
                    .font(Theme.TypeScale.captionTabular)
                    .multilineTextAlignment(.trailing)
                    .frame(maxWidth: 54)
            } minimal: {
                dot(context, 9)
            }
            .keylineTint(Theme.violet)
            .widgetURL(URL(string: "nebula://now"))
        }
    }

    private typealias Context = ActivityViewContext<RecordingActivity>

    private func lockCard(_ context: Context) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                NebulaMark(size: 24)
                Text(context.state.game)
                    .font(Theme.TypeScale.controlSemibold)
                    .foregroundStyle(Theme.ink)
                    .lineLimit(1)
                Spacer(minLength: 6)
                dot(context, 7)
                Text(word(context))
                    .font(Theme.TypeScale.segmentCompact)
                    .foregroundStyle(tint(context))
            }
            HStack(alignment: .firstTextBaseline) {
                clock(context)
                    .font(.system(size: 44, weight: .medium).monospacedDigit())
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
                Spacer(minLength: 8)
                detail(context)
            }
            buttons(context)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
    }

    private func buttons(_ context: Context) -> some View {
        HStack(spacing: 8) {
            if context.state.state == "paused" {
                WidgetButton(title: "Resume", symbol: "play.fill", intent: ResumeRecordingIntent(), strong: true)
            } else {
                WidgetButton(title: "Pause", symbol: "pause.fill", intent: PauseRecordingIntent())
            }
            if context.state.replay {
                WidgetButton(title: "Replay", symbol: "gobackward", intent: SaveReplayIntent(), strong: true)
            }
            Link(destination: URL(string: "nebula://now/stop")!) {
                HStack(spacing: 6) {
                    Image(systemName: "stop.fill").font(Theme.TypeScale.icon(12, weight: .semibold))
                    Text("Stop").font(Theme.TypeScale.segment)
                }
                .foregroundStyle(Theme.coralText)
                .frame(maxWidth: .infinity, minHeight: 36)
                .background(Capsule().fill(Theme.coral.opacity(0.24)))
            }
        }
    }

    private func detail(_ context: Context) -> some View {
        Text(context.isStale
            ? "Last seen \(StudioFormat.time(context.state.seen))"
            : (context.state.output.isEmpty ? "—" : context.state.output))
            .font(Theme.TypeScale.caption)
            .foregroundStyle(Theme.ink2)
            .lineLimit(1)
    }

    private func dot(_ context: Context, _ size: CGFloat) -> some View {
        Circle().fill(tint(context)).frame(width: size, height: size)
    }

    private func tint(_ context: Context) -> Color {
        if context.isStale { return Theme.ink3 }
        return context.state.state == "paused" ? Theme.ink2 : Theme.gold
    }

    private func word(_ context: Context) -> String {
        if context.isStale { return "Not updated" }
        return context.state.state == "paused" ? "Paused" : "Recording"
    }

    @ViewBuilder private func clock(_ context: Context) -> some View {
        if let frozen = context.state.frozen {
            Text(frozen).monospacedDigit().foregroundStyle(Theme.ink2)
        } else {
            Text(timerInterval: context.state.clockStart ... context.state.clockStart.addingTimeInterval(99 * 3600), countsDown: false)
                .monospacedDigit()
                .foregroundStyle(tint(context))
        }
    }
}

import ActivityKit
import SwiftUI
import WidgetKit

/// The recording on the lock screen and in the Dynamic Island. Pause and Save
/// replay act without opening the app. Stop opens it and asks first, because a
/// stopped recording can't be picked up again.
struct RecordingCard: Widget {
    private typealias Context = ActivityViewContext<RecordingActivity>

    var body: some WidgetConfiguration {
        ActivityConfiguration(for: RecordingActivity.self) { context in
            lockCard(context)
                .environment(\.look, look(context))
                .activityBackgroundTint(look(context).ground)
                .activitySystemActionForegroundColor(look(context).ink.color)
                .widgetURL(URL(string: "nebula://now"))
        } dynamicIsland: { context in
            let look = look(context)
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Text(context.state.game).font(.display(22, .regular)).foregroundStyle(look.ink.color).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    clock(context).font(.display(22)).multilineTextAlignment(.trailing).frame(maxWidth: 92)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 10) {
                        detail(context)
                        buttons(context)
                    }
                    .padding(.top, 2)
                    .environment(\.look, look)
                }
            } compactLeading: {
                mark(context).padding(.leading, 3)
            } compactTrailing: {
                clock(context).font(.caption.weight(.medium)).multilineTextAlignment(.trailing).frame(maxWidth: 54)
            } minimal: {
                mark(context)
            }
            .keylineTint(look.p3)
            .widgetURL(URL(string: "nebula://now"))
        }
    }

    private func paused(_ context: Context) -> Bool { context.state.state == "paused" }
    private func look(_ context: Context) -> Look { context.isStale || paused(context) ? .idle : .recording }

    private func lockCard(_ context: Context) -> some View {
        let look = look(context)
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                mark(context)
                Text(context.isStale ? "Not updated" : paused(context) ? "Paused" : "Recording")
                    .font(.footnote.weight(.semibold)).foregroundStyle(look.ink.color)
                Spacer(minLength: 6)
                detail(context)
            }
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(context.state.game).font(.display(28, .regular)).foregroundStyle(look.ink.color).lineLimit(1).minimumScaleFactor(0.7)
                Spacer(minLength: 0)
                clock(context).font(.display(38)).lineLimit(1).minimumScaleFactor(0.6).multilineTextAlignment(.trailing).frame(maxWidth: 140)
            }
            .padding(.top, 4)
            buttons(context).padding(.top, 10)
        }
        .padding(16)
    }

    private func buttons(_ context: Context) -> some View {
        HStack(spacing: 8) {
            if paused(context) {
                WidgetButton(title: "Resume", intent: ResumeRecordingIntent(), strong: true)
            } else {
                WidgetButton(title: "Pause", intent: PauseRecordingIntent())
            }
            if context.state.replay { WidgetButton(title: "Save replay", intent: SaveReplayIntent(), strong: !paused(context)) }
            Link(destination: URL(string: "nebula://now/stop")!) { WidgetPlate(title: "Stop") }
        }
    }

    private func detail(_ context: Context) -> some View {
        Text(context.isStale ? "Last seen \(StudioFormat.time(context.state.seen))" : context.state.output)
            .font(.caption).foregroundStyle(look(context).ink2.color).lineLimit(1)
    }

    private func mark(_ context: Context) -> some View {
        RecMark(paused: paused(context), size: 10).environment(\.look, look(context))
    }

    @ViewBuilder private func clock(_ context: Context) -> some View {
        if let frozen = context.state.frozen {
            Text(frozen).monospacedDigit().foregroundStyle(look(context).ink2.color)
        } else {
            Text(timerInterval: context.state.clockStart ... context.state.clockStart.addingTimeInterval(99 * 3600), countsDown: false)
                .monospacedDigit()
                .foregroundStyle(look(context).p4)
        }
    }
}

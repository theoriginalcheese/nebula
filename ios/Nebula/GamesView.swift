import SwiftUI
import UIKit

/// The capture choices in the window's words.
enum Capture {
    static let all: [(value: String, title: String)] = [
        ("default", "As usual"), ("both", "Record and replay"), ("record", "Record"), ("buffer", "Replay only"),
    ]
    static let answers = Array(all.dropFirst())

    static func phrase(_ value: String) -> String {
        switch value {
        case "both": "record it and keep a replay"
        case "record": "record it"
        case "buffer": "only keep a replay"
        default: "treat it like the others"
        }
    }

    static func after(_ value: String) -> String {
        let order = all.map(\.value)
        return order[((order.firstIndex(of: value) ?? 0) + 1) % order.count]
    }
}

struct GamesView: View {
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var stage: Stage
    @Environment(\.look) private var look

    private var games: [Game] { model.studio?.gamesByRecent ?? [] }
    private var chosen: Game? { games.first { $0.id == stage.game } ?? games.first }

    var body: some View {
        Page(sky: 0.38) { _ in
            if let game = chosen {
                sentence(game)
                PictureStrip(games: games, chosen: game.id) { stage.game = $0 }.padding(.top, 28)
            } else {
                Text("No games yet").font(.display(54)).foregroundStyle(look.ink.color)
                Text("Open one on the PC and it shows up here.").font(.body).foregroundStyle(look.ink2.color).padding(.top, 8)
            }
            if let note = model.undoNote {
                HStack {
                    Text(note).font(.callout).foregroundStyle(look.ink.color)
                    Spacer()
                    WordButton("Undo", strong: true) { model.undoClassify() }
                }
                .padding(.top, 20)
            }
            asking
            usual.padding(.top, 34)
            leftAlone.padding(.top, 34)
        }
        .onAppear(perform: choose)
        .onChange(of: games.map(\.id)) { choose() }
    }

    private func choose() {
        if !games.contains(where: { $0.id == stage.game }) { stage.game = games.first?.id }
    }

    // MARK: - One game, as a sentence

    private func sentence(_ game: Game) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("When \(Text(game.name).foregroundStyle(look.p3)) opens,")
                .font(.display(46))
                .foregroundStyle(look.ink.color)
                .minimumScaleFactor(0.6)
                .lineLimit(3)
                .accessibilityAddTraits(.isHeader)
            Button {
                UISelectionFeedbackGenerator().selectionChanged()
                model.setCapture(game, Capture.after(game.capture))
            } label: {
                Text(Capture.phrase(game.capture) + ".")
                    .font(.display(46))
                    .underline(true, pattern: .dot, color: look.p3)
                    .foregroundStyle(look.ink.color)
                    .multilineTextAlignment(.leading)
                    .minimumScaleFactor(0.6)
                    .lineLimit(2)
            }
            .buttonStyle(Press())
            .disabled(model.link != .online)
            .opacity(model.link == .online ? 1 : 0.4)
            .accessibilityHint("Changes what Nebula does with this game")
            Text(facts(game))
                .font(.callout)
                .foregroundStyle(look.ink2.color)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 12)
            HStack(spacing: 28) {
                if game.clipCount > 0 { WordButton("Open its folder", strong: true) { model.folderRoute = game.id } }
                WordButton("Not a game") { model.reclassify(exe: game.name, isGame: false) }
                    .disabled(model.link != .online)
            }
            .padding(.top, 6)
        }
        .shadow(color: look.ground.opacity(0.9), radius: 8)
    }

    private func facts(_ game: Game) -> String {
        var out = game.clipCount > 0
            ? "\(StudioFormat.count(game.clipCount, "clip")), \(StudioFormat.bytes(game.bytes)) recorded."
            : "Nothing recorded yet."
        let week = game.weekPlaytime.reduce(0, +)
        if week >= 60 { out += " \(StudioFormat.hours(week)) of it this week." }
        out += game.source == "steam" ? " Nebula knew it from Steam." : game.source == "prompt" ? " Added just now." : ""
        return out
    }

    // MARK: - New programs

    @ViewBuilder private var asking: some View {
        let rows = model.studio?.pending ?? []
        if !rows.isEmpty {
            Heading(rows.count == 1 ? "Is this a game?" : "Are these games?").padding(.top, 34)
            ForEach(rows.prefix(3)) { item in
                HStack(spacing: 18) {
                    Text(item.exe)
                        .font(.callout.weight(.medium))
                        .foregroundStyle(look.ink.color)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 0)
                    WordButton("Not a game") { model.classify(item, isGame: false, capture: "default") }
                    WordButton("It’s a game", strong: true) { model.classifyID = item.id }
                }
                .frame(minHeight: 54)
                .overlay(alignment: .bottom) { Hairline() }
            }
            if rows.count > 3 {
                Text("And \(rows.count - 3) more after these.").font(.footnote).foregroundStyle(look.mute.color).padding(.top, 10)
            }
        }
    }

    // MARK: - Everything else

    private var usual: some View {
        VStack(alignment: .leading, spacing: 0) {
            Heading("As usual means")
            Choice(options: Capture.answers, chosen: model.studio?.settings.launchCapture ?? "record") { next in
                model.setSetting("launchCapture", next)
            }
            .disabled(model.link != .online)
            .padding(.top, 4)
            WordButton("Add a game by its file name") { model.addGame = true }.padding(.top, 6)
        }
    }

    @ViewBuilder private var leftAlone: some View {
        let others = model.studio?.nonGames ?? []
        if !others.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                Heading("Never recorded")
                Text("Hold one to make it a game.").font(.footnote).foregroundStyle(look.mute.color).padding(.top, 4)
                Flow(gap: 20) {
                    ForEach(others) { item in
                        Text(item.displayName)
                            .font(.callout)
                            .foregroundStyle(look.ink2.color)
                            .frame(minHeight: 40)
                            .contentShape(Rectangle())
                            .contextMenu {
                                Button("Mark as game") { model.reclassify(exe: item.exe, isGame: true) }
                            }
                            .accessibilityAction(named: "Mark as game") { model.reclassify(exe: item.exe, isGame: true) }
                    }
                }
                .padding(.top, 8)
            }
        }
    }
}

/// A box you type in, with its name above and a line below.
struct Field: View {
    let name: String
    @Binding var text: String
    var hint = ""
    var secret = false
    var keyboard: UIKeyboardType = .default
    @Environment(\.look) private var look

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(name).font(.footnote).foregroundStyle(look.mute.color)
            Group {
                if secret {
                    SecureField("", text: $text)
                } else {
                    TextField("", text: $text, prompt: Text(hint).foregroundStyle(look.mute.color.opacity(0.7)))
                        .keyboardType(keyboard)
                }
            }
            .font(.title3)
            .foregroundStyle(look.ink.color)
            .tint(look.p3)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .frame(minHeight: 40)
            .accessibilityLabel(name)
        }
        .padding(.top, 12)
        .overlay(alignment: .bottom) { Hairline() }
    }
}

struct AddGameSheet: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @State private var exe = ""

    var body: some View {
        let name = exe.trimmingCharacters(in: .whitespacesAndNewlines)
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline) {
                    Text("Add a game").font(.display(40)).foregroundStyle(look.ink.color).accessibilityAddTraits(.isHeader)
                    Spacer()
                    WordButton("Cancel") { model.addGame = false }
                }
                Text("Type the program’s file name as it is on \(model.studioHost).")
                    .font(.callout).foregroundStyle(look.ink2.color).padding(.top, 4)
                Field(name: "File name", text: $exe, hint: "game.exe").padding(.top, 14)
                ActButton(title: "Add as a game", wide: true) {
                    model.reclassify(exe: name, isGame: true)
                    model.addGame = false
                }
                .disabled(name.isEmpty || model.link != .online)
                .opacity(name.isEmpty || model.link != .online ? 0.4 : 1)
                .padding(.top, 26)
            }
            .padding(24)
        }
    }
}

/// Nebula saw a program it doesn't know.
struct ClassifySheet: View {
    let item: PendingApp
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @State private var capture = "record"

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                PixelIcon(name: "games", size: 48)
                Text("Is this a game?")
                    .font(.display(50))
                    .foregroundStyle(look.ink.color)
                    .padding(.top, 18)
                    .accessibilityAddTraits(.isHeader)
                if let seen = item.seenAt {
                    TimelineView(.periodic(from: .now, by: 1)) { at in
                        Text("New on \(model.studioHost), \(StudioFormat.relative(seen, now: at.date)).")
                    }
                    .font(.callout).foregroundStyle(look.ink2.color).padding(.top, 4)
                }
                VStack(spacing: 0) {
                    Fact("Program", item.exe)
                    Fact("Window", window)
                    Fact("Steam", item.inSteam ? "In your library" : "Not in your library")
                }
                .padding(.top, 20)
                Text("If it is, Nebula should").font(.callout).foregroundStyle(look.ink2.color).padding(.top, 28)
                Choice(options: Capture.answers, chosen: capture) { capture = $0 }
            }
            .padding(24)
        }
        .scrollBounceBehavior(.basedOnSize)
        // The answers stay put however long the page gets.
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 4) {
                ActButton(title: "It’s a game — \(verb)", wide: true) { answer(true) }
                WordButton("Not a game") { answer(false) }
                Text("Nebula asks once and remembers. Change it any time in Games.")
                    .font(.footnote).foregroundStyle(look.mute.color).multilineTextAlignment(.center)
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 14)
            .background(look.ground)
        }
        .onAppear { capture = model.studio?.settings.launchCapture ?? "record" }
        .onChange(of: item.id) { capture = model.studio?.settings.launchCapture ?? "record" }
    }

    private func answer(_ isGame: Bool) {
        UINotificationFeedbackGenerator().notificationOccurred(.success)
        model.classify(item, isGame: isGame, capture: isGame ? capture : "default")
    }

    private var window: String {
        let mode = item.fullscreen ? "Full screen" : "In a window"
        return item.width > 0 && item.height > 0 ? "\(mode), \(item.width) × \(item.height)" : mode
    }

    private var verb: String {
        switch capture {
        case "buffer": "keep a replay"
        case "both": "record and keep a replay"
        default: "record it"
        }
    }
}

import SwiftUI

enum ClipSort: String, CaseIterable {
    case newest = "Newest"
    case longest = "Longest"
    case largest = "Largest"
    case marks = "Most marks"

    func sorted(_ clips: [Clip]) -> [Clip] {
        switch self {
        case .newest: clips.sorted { ($0.createdAt ?? .distantPast) > ($1.createdAt ?? .distantPast) }
        case .longest: clips.sorted { ($0.duration ?? -1) > ($1.duration ?? -1) }
        case .largest: clips.sorted { ($0.bytes ?? -1) > ($1.bytes ?? -1) }
        case .marks: clips.sorted { $0.highlights.count > $1.highlights.count }
        }
    }
}

struct ClipsView: View {
    let open: (ClipDest) -> Void
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var stage: Stage
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm
    @State private var recent = false
    @State private var query = ""
    @State private var searching: Task<Void, Never>?

    private var folders: [Game] { (model.studio?.gamesByRecent ?? []).filter { $0.clipCount > 0 } }
    private var chosen: Game? { folders.first { $0.id == stage.clipGame } ?? folders.first }

    var body: some View {
        Page(sky: recent ? 0.2 : 0.36) { _ in
            Choice(options: [(false, "Folders"), (true, "Recently recorded")], chosen: recent, font: .display(22, .regular)) { next in
                withAnimation(calm ? nil : .easeInOut(duration: 0.3)) { recent = next }
            }
            if recent {
                latest
            } else if let chosen {
                folder(chosen)
            } else {
                empty
            }
        }
        .onAppear(perform: choose)
        .onChange(of: folders.map(\.id)) { choose() }
        .onChange(of: query) { search() }
    }

    private func choose() {
        if !folders.contains(where: { $0.id == stage.clipGame }) { stage.clipGame = folders.first?.id }
    }

    private var empty: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("No clips yet").font(.display(54)).foregroundStyle(look.ink.color)
            Text("When a game starts, Nebula records it and files the clip in that game’s own folder.")
                .font(.body).foregroundStyle(look.ink2.color)
        }
        .padding(.top, 20)
    }

    // MARK: - Folders

    @ViewBuilder private func folder(_ game: Game) -> some View {
        Text(game.name)
            .font(.display(58))
            .foregroundStyle(look.ink.color)
            .lineLimit(2)
            .minimumScaleFactor(0.55)
            .shadow(color: look.ground.opacity(0.9), radius: 8)
            .padding(.top, 18)
            .accessibilityAddTraits(.isHeader)
        Text("\(StudioFormat.count(game.clipCount, "clip")), \(StudioFormat.bytes(game.bytes)) recorded")
            .font(.body)
            .foregroundStyle(look.ink2.color)
            .padding(.top, 6)
        ActButton(title: "Open folder") { open(.folder(game.id)) }.padding(.top, 20)
        PictureStrip(games: folders, chosen: game.id) { id in
            if stage.clipGame == id { open(.folder(id)) } else { stage.clipGame = id }
        }
        .padding(.top, 34)
    }

    // MARK: - Recently recorded

    private var found: [Clip] {
        let wanted = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = wanted.isEmpty ? model.studio?.clips ?? [] : model.listed ?? model.studio?.clips ?? []
        guard !wanted.isEmpty, model.listed == nil else { return ClipSort.newest.sorted(base) }
        return ClipSort.newest.sorted(base.filter { clip in
            clip.game.name.localizedCaseInsensitiveContains(wanted) || clip.file.localizedCaseInsensitiveContains(wanted)
                || clip.highlights.contains { ($0.label ?? "").localizedCaseInsensitiveContains(wanted) }
        })
    }

    @ViewBuilder private var latest: some View {
        HStack(spacing: 12) {
            PixelIcon(name: "search", size: 24, bright: !query.isEmpty)
            TextField("", text: $query, prompt: Text("Search clips").foregroundStyle(look.mute.color))
                .font(.body)
                .foregroundStyle(look.ink.color)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.search)
                .accessibilityLabel("Search clips")
            if !query.isEmpty { WordButton("Clear") { query = "" } }
        }
        .frame(minHeight: 52)
        .overlay(alignment: .bottom) { Hairline() }
        .padding(.top, 10)

        let clips = found
        if clips.isEmpty {
            Text(query.isEmpty ? "No clips yet." : "Nothing matches that.")
                .font(.body).foregroundStyle(look.ink2.color).padding(.top, 24)
        }
        LazyVStack(spacing: 0) {
            ForEach(clips) { clip in ClipRow(clip: clip) { open(.clip(clip.id)) } }
        }
    }

    private func search() {
        searching?.cancel()
        searching = Task {
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard !Task.isCancelled else { return }
            model.refreshClips(query: query, gameId: nil)
        }
    }
}

private struct ClipRow: View {
    let clip: Clip
    let open: () -> Void
    @Environment(\.look) private var look

    var body: some View {
        Button(action: open) {
            HStack(spacing: 16) {
                LitPicture(reference: clip.thumbnailURL).frame(width: 128, height: 72)
                VStack(alignment: .leading, spacing: 4) {
                    Text(clip.label).font(.callout.weight(.semibold)).foregroundStyle(look.ink.color)
                    Text(clip.createdAt.map { StudioFormat.dayAndTime($0, now: Date()) } ?? clip.file)
                        .font(.footnote).foregroundStyle(look.ink2.color)
                    Text(clip.detail(dated: false)).font(.footnote).foregroundStyle(look.mute.color)
                }
                .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.vertical, 14)
            .overlay(alignment: .bottom) { Hairline() }
        }
        .buttonStyle(Press())
        .accessibilityElement(children: .combine)
    }
}

/// The games as pictures in a row, the chosen one bigger.
struct PictureStrip: View {
    let games: [Game]
    let chosen: String?
    let pick: (String) -> Void
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @Environment(\.calm) private var calm

    var body: some View {
        ScrollViewReader { reader in
            ScrollView(.horizontal) {
                HStack(alignment: .bottom, spacing: 12) {
                    ForEach(games) { game in
                        let on = game.id == chosen
                        Button { pick(game.id) } label: {
                            VStack(alignment: .leading, spacing: 8) {
                                LitPicture(reference: game.coverURL ?? model.studio?.newestStill(of: game.id), chosen: on)
                                    .frame(width: on ? 176 : 132, height: on ? 104 : 78)
                                Text(game.name)
                                    .font(.footnote.weight(on ? .semibold : .regular))
                                    .foregroundStyle(on ? look.ink.color : look.mute.color)
                                    .lineLimit(1)
                                    .frame(width: on ? 176 : 132, alignment: .leading)
                            }
                        }
                        .buttonStyle(Press())
                        .id(game.id)
                        .accessibilityLabel(game.name)
                        .accessibilityAddTraits(on ? .isSelected : [])
                    }
                }
                .padding(.horizontal, 24)
            }
            .scrollIndicators(.hidden)
            .padding(.horizontal, -24)
            .animation(calm ? nil : .easeOut(duration: 0.25), value: chosen)
            .onChange(of: chosen) { _, id in
                guard let id else { return }
                withAnimation(calm ? nil : .easeOut(duration: 0.3)) { reader.scrollTo(id, anchor: .center) }
            }
        }
    }
}

/// One game's recordings.
struct FolderView: View {
    let gameID: String
    let back: () -> Void
    let open: (ClipDest) -> Void
    @EnvironmentObject private var model: AppModel
    @Environment(\.look) private var look
    @State private var sort = ClipSort.newest

    var body: some View {
        let game = model.studio?.games.first { $0.id == gameID }
        let clips = sort.sorted((model.listed ?? model.studio?.clips ?? []).filter { $0.game.id == gameID })
        Page { _ in
            WordButton("‹ All folders", action: back).padding(.top, -44)
            Text(game?.name ?? clips.first?.game.name ?? "Clips")
                .font(.display(46))
                .foregroundStyle(look.ink.color)
                .lineLimit(2)
                .minimumScaleFactor(0.6)
                .shadow(color: look.ground.opacity(0.9), radius: 8)
                .padding(.top, 64)
                .accessibilityAddTraits(.isHeader)
            if let game {
                Text("\(StudioFormat.count(game.clipCount, "clip")), \(StudioFormat.bytes(game.bytes)) recorded")
                    .font(.callout).foregroundStyle(look.ink2.color).padding(.top, 4)
            }
            if clips.count > 1 {
                Choice(options: ClipSort.allCases.map { ($0, $0.rawValue) }, chosen: sort, font: .subheadline) { sort = $0 }
                    .padding(.top, 14)
            }
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 14), GridItem(.flexible())], spacing: 24) {
                ForEach(clips) { clip in ClipTile(clip: clip) { open(.clip(clip.id)) } }
            }
            .padding(.top, 16)
            if clips.isEmpty {
                Text("Nothing here yet.").font(.body).foregroundStyle(look.ink2.color).padding(.top, 8)
            }
        }
        // The first snapshot carries the newest clips only; ask for all of this game's.
        .onAppear { model.refreshClips(query: "", gameId: gameID) }
        .onChange(of: model.link) { _, link in if link == .online { model.refreshClips(query: "", gameId: gameID) } }
        // Something finished recording or was copied while this was open.
        .onChange(of: game?.clipCount) { model.refreshClips(query: "", gameId: gameID) }
        .onDisappear { model.forgetClips(of: gameID) }
    }
}

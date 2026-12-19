import Foundation

/// Zelda / ALTTP–oriented quick prompts for on-the-go hacking (insert into chat).
public enum ZeldaWorkflows {
    public struct Preset: Identifiable, Sendable {
        public let id: String
        public let title: String
        public let prompt: String

        public init(id: String, title: String, prompt: String) {
            self.id = id
            self.title = title
            self.prompt = prompt
        }
    }

    public static let presets: [Preset] = [
        Preset(
            id: "bank-headroom",
            title: "Audit Bank $31/$2B/$76/$79 Headroom",
            prompt:
            "Inspect Config/allocation_ownership.json and report remaining headroom in Bank $31 (near 70 B left after Core/oam_alloc_guard.asm), Bank $2B (ganondorf_cinema.asm near $2BF000), and newly freed Banks $76, $79, and $7E. Recommend the safest spill targets."
        ),
        Preset(
            id: "gauntlet-triage",
            title: "Triage Wayward & Ranch Gauntlet Fails",
            prompt:
            "Inspect Tests/test_ranch_npcs_and_powder_malon.py, Tests/test_town_sprite_thinning_guard.py, and Scripts/QA/lakesnes_gauntlet.py to diagnose why ranch_epona_and_ow11 (lag00=3) and wayward_villager_collision (48 vs 50 talks) fail on master."
        ),
        Preset(
            id: "oam-overrun",
            title: "Audit OAM Guard & Helmet ChuChu ($79)",
            prompt:
            "Inspect Core/oam_alloc_guard.asm and Sprites/Enemies/helmet_chuchu.asm (recently moved to Bank $79). Verify the SoldierPrep $06902A OAM window reallocation and subtype >= $04 fallback have no bank or DBR hazards."
        ),
        Preset(
            id: "msg-overflow",
            title: "Verify Bank $76 Message Overflow",
            prompt:
            "Inspect Data/dialogue/expanded_messages.json and Scripts/Build/validate_expanded_message_source.py for the 13 spilled messages ($28B, $2B8-$2C3) in $768000-$76EFFF. Confirm Bank $2F tail reserve and $76F060 (Manta_CarryRiderOrbs_Long) boundary safety."
        ),
        Preset(
            id: "glacier-igloo",
            title: "Debug Glacier Igloo ($BE/$BF W4 $FC)",
            prompt:
            "Inspect Scripts/Build/special_overworld_resources.py and Data/graphics/glacier_igloo/gFC_slot0.txt to trace why W4 $FC Glacier Igloo placement on maps $BE/$BF hits a z3ed save side effect."
        ),
        Preset(
            id: "ganon-cinema",
            title: "Review Ganondorf Cinema & Keep $012C",
            prompt:
            "Inspect Sprites/Bosses/ganondorf_cinema.asm and Tests/test_ganondorf_cinema.py. Verify CineFx_FrameTick CGADSUB $23 vs LayerEffect_Ganon, hit-stop re-arming, and what Entrance $75 needs for the 512x512 Keep $012C camera."
        ),
    ]

    /// Slash commands implemented by `handle_command` in `src/app/serve.py`.
    public static let slashHints: [(label: String, cmd: String, args: [String])] = [
        ("Sessions", "/sessions", []),
        ("Status", "/status", []),
    ]
}

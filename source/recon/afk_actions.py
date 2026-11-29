"""The kinds of player actions the AFK tracker knows, and what each one is (README section 5.4)"""

from dataclasses import dataclass

CLICK, MENU, TALK, MOVE, PASSIVE = "click", "menu", "talk", "move", "passive"

CATEGORIES = {
    CLICK: "single actions; judged for machine-like timing",
    MENU: "inventory and hotbar actions; judged like clicks, and count as variety",
    TALK: "chat, commands, signs, books; only count as variety",
    MOVE: "walking and looking around; show that the player is not standing still",
    PASSIVE: "happens without the player doing anything; ignored",
}


@dataclass(frozen=True)
class Action:
    kind: str  # the name to use in the log
    category: str
    packet: str  # the packet the game client sends (names differ a little between versions)
    stalls: str  # how it is used to stay online
    aliases: tuple[str, ...] = ()


ACTIONS = (
    Action("swing", CLICK, "Swing Arm", "autoclicker on attack, empty swings, auto-attack farms", ("attack", "hit", "punch", "arm_swing", "animation", "click", "left_click", "leftclick")),
    Action("dig", CLICK, "Player Action (start, cancel and finish digging)", "holding left click on a block, auto-miners, mob-farm AFK spots", ("break", "mine", "block_break", "break_block")),
    Action("use_item", CLICK, "Use Item", "holding right click: eating, fishing rod, bow, shield, auto-fishers", ("use", "right_click", "rightclick", "fish", "fishing", "cast")),
    Action("place", CLICK, "Use Item On", "placing and removing a block over and over", ("block_place", "place_block")),
    Action("interact", CLICK, "Interact", "right-clicking a villager, animal or minecart; attacking an entity", ("interact_entity", "entity", "attack_entity")),
    Action("bell", CLICK, "Use Item On (a bell)", "ringing a bell; a bell only rings once every few ticks", ("ring",)),
    Action("lever", CLICK, "Use Item On (a lever)", "flipping a lever back and forth, often with a timer", ("switch",)),
    Action("button", CLICK, "Use Item On (a button)", "pressing a button on a loop", ("press",)),
    Action("door", CLICK, "Use Item On (a door, trapdoor or fence gate)", "opening and closing a door", ("trapdoor", "gate", "fence_gate")),
    Action("noteblock", CLICK, "Use Item On (a note block, repeater or comparator)", "tuning a note block or repeater again and again", ("note_block", "repeater", "comparator")),
    Action("container", CLICK, "Use Item On + Close Container", "opening and closing a chest, barrel or furnace", ("chest", "barrel", "open_container", "furnace")),
    Action("jump", CLICK, "Player Input (or a movement packet that changes the on-ground flag)", "jumping on the spot", ("hop",)),
    Action("sneak", CLICK, "Player Input or Player Command", "tapping sneak over and over", ("crouch", "shift")),
    Action("sprint", CLICK, "Player Input or Player Command", "toggling sprint", ()),
    Action("hotbar", MENU, "Set Held Item", "scrolling or switching the hotbar slot on a timer", ("scroll", "slot", "held_item")),
    Action("inventory", MENU, "Click Container + Close Container", "opening the inventory and moving items", ("click_slot", "container_click", "craft", "recipe")),
    Action("drop", MENU, "Player Action (drop item)", "dropping an item, dropper and hopper loops", ("drop_item",)),
    Action("swap", MENU, "Player Action (swap item with off hand)", "swapping hands on a timer", ("offhand", "swap_hands")),
    Action("pick", MENU, "Pick Item", "middle click on a block", ("pick_item",)),
    Action("creative", MENU, "Set Creative Mode Slot", "creative mode inventory", ("creative_slot",)),
    Action("chat", TALK, "Chat Message", "typing a message on a timer, a single dot, 'afk'", ("message", "say")),
    Action("command", TALK, "Chat Command", "a command on a timer; some plugins count commands as activity", ("cmd",)),
    Action("sign", TALK, "Update Sign", "editing a sign", ("book", "edit_book")),
    Action("move", MOVE, "Set Player Position (and Rotation)", "walking in circles, auto-walk, a scripted path", ("walk", "run", "fly", "swim", "position", "position_look", "elytra")),
    Action("look", MOVE, "Set Player Rotation", "turning the camera slowly", ("rotate", "turn", "yaw", "pitch", "camera")),
    Action("keep_alive", PASSIVE, "Keep Alive and Pong", "the client answers by itself, so it proves nothing", ("keepalive", "ping", "pong", "heartbeat")),
    Action("teleport_confirm", PASSIVE, "Confirm Teleportation", "the client answers a teleport by itself", ("teleport", "confirm_teleport")),
    Action("settings", PASSIVE, "Client Information, Plugin Message, Resource Pack Response", "sent by the client when joining or changing options", ("client_info", "brand", "plugin_message", "resource_pack")),
    Action("vehicle", PASSIVE, "Move Vehicle, Steer Boat", "riding a boat, minecart or animal that moves by itself, so the packets are not the player's doing", ("ride", "boat", "minecart", "move_vehicle", "steer_boat")),
    Action("pushed", PASSIVE, "Set Player Position", "water streams, pistons, bubble columns and knockback move the player without any input", ("knockback", "water", "piston", "bubble_column", "fall", "ground")),
)

LOOKUP: dict[str, Action] = {}
for _action in ACTIONS:
    for _name in (_action.kind, *_action.aliases):
        LOOKUP.setdefault(_name, _action)


def find(kind: str) -> Action | None:
    return LOOKUP.get(kind.strip().lower().replace("-", "_").replace(" ", "_"))


def canonical(kind: str) -> str:
    """The standard name for a log name. A name nobody knows stays as it is"""
    action = find(kind)
    return action.kind if action else kind.strip().lower()


def category(kind: str) -> str:
    """Unknown names count as plain clicks, so a log that uses its own words still works"""
    action = find(kind)
    return action.category if action else CLICK


def table() -> str:
    width = max(len(action.kind) for action in ACTIONS)
    lines = ["Kinds of actions recon-afk knows (use these names in the log, or an alias)", ""]
    for name, text in CATEGORIES.items():
        lines.append(f"{name.upper()}: {text}")
        for action in ACTIONS:
            if action.category == name:
                alias = f" (also: {', '.join(action.aliases)})" if action.aliases else ""
                lines.append(f"  {action.kind:<{width}}  {action.packet}. {action.stalls}{alias}")
        lines.append("")
    lines.append("Any other name counts as a click.")
    return "\n".join(lines)

"""Race-specific Planets.nu rules and numeric traits.

Planets.nu ``raceid`` values and mechanics that differ by race belong here, not in
analytics or accelerated-start helpers. Game-wide homeworld defaults stay elsewhere.
"""

from api.models.game import GameSettings

BIRD_MEN_RACE_ID = 3
EVIL_EMPIRE_RACE_ID = 8
HORWASP_RACE_ID = 12
SOLAR_FEDERATION_RACE_ID = 1
PRIVATEER_RACE_ID = 5
CRYSTAL_RACE_ID = 7

EVIL_EMPIRE_FREE_STARBASE_FIGHTERS_BASE = 5

DEFAULT_PREFERRED_HOMEWORLD_TEMP_W = 50
CRYSTAL_DESERT_PREFERRED_HOMEWORLD_TEMP_W = 100


def is_evil_empire(race_id: int) -> bool:
    return race_id == EVIL_EMPIRE_RACE_ID


def is_horwasp(race_id: int) -> bool:
    return race_id == HORWASP_RACE_ID


def receives_creation_starting_ship(race_id: int) -> bool:
    """Whether a slot of this race starts with a creation starting ship (Horwasps do not).

    Starting ships come with the homeworld when the game is created. Fleet seed
    counts keep their own Horwasp baseline; this answers only what game creation hands out.
    """
    return not is_horwasp(race_id)


def is_solar_federation(race_id: int) -> bool:
    """Solar Federation (raceid 1) -- Super Refit can arm unarmed military hulls later."""
    return race_id == SOLAR_FEDERATION_RACE_ID


def is_privateer(race_id: int) -> bool:
    """The Privateer Bands (raceid 5) -- Rob + tow-capture can relocate owned ships."""
    return race_id == PRIVATEER_RACE_ID


def is_crystal(race_id: int) -> bool:
    return race_id == CRYSTAL_RACE_ID


def preferred_homeworld_temp_w(race_id: int) -> int:
    """Race climate catalog preferred planet temperature for homeworld baseline profile.

    Crystal defaults to 100 deg W (desert peak). Per-game desert-advantage settings
    probe is deferred -- Crystal always uses the desert preferred temp until then.
    """
    if race_id == CRYSTAL_RACE_ID:
        return CRYSTAL_DESERT_PREFERRED_HOMEWORLD_TEMP_W
    return DEFAULT_PREFERRED_HOMEWORLD_TEMP_W


def evil_empire_free_starbase_fighters_per_host_turn(settings: GameSettings) -> int:
    """Free fighters an Evil Empire starbase may build each host turn when stocked."""
    return EVIL_EMPIRE_FREE_STARBASE_FIGHTERS_BASE + settings.freestarbasefighters5adjustment

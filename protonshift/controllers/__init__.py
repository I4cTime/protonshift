"""QObject controllers - the bridge layer between the Python core and QML.

Each controller wraps one slice of the domain core and exposes it to QML as
``Property``/``Signal``/``Slot`` members. This replaces the old FastAPI routes:
same domain logic behind it, but called in-process instead of over HTTP.
"""

from .about_controller import AboutController
from .diagnose_controller import DiagnoseController
from .display_controller import DisplayController
from .env_controller import EnvController
from .fix_pack_controller import FixPackController
from .game_tools_controller import GameToolsController
from .gamepad_controller import GamepadController
from .games_controller import GamesController
from .gamescope_controller import GamescopeController
from .ge_proton_controller import GeProtonController
from .health_controller import HealthController
from .heroic_controller import HeroicController
from .launch_controller import LaunchOptionsController
from .mangohud_controller import MangoHudController
from .per_app_scopebuddy_controller import PerAppScopeBuddyController
from .per_game_mangohud_controller import PerGameMangoHudController
from .profiles_controller import ProfilesController
from .proton_log_controller import ProtonLogController
from .protondb_controller import ProtonDbController
from .protontricks_controller import ProtontricksController
from .saves_controller import SavesController
from .scopebuddy_controller import ScopeBuddyController
from .scopebuddy_envvars_controller import ScopeBuddyEnvvarsController
from .sound_controller import SoundController
from .system_controller import SystemController
from .theme_controller import ThemeController

__all__ = [
    "AboutController",
    "DiagnoseController",
    "DisplayController",
    "EnvController",
    "FixPackController",
    "GameToolsController",
    "GamepadController",
    "GamesController",
    "GamescopeController",
    "GeProtonController",
    "HealthController",
    "HeroicController",
    "LaunchOptionsController",
    "MangoHudController",
    "PerAppScopeBuddyController",
    "PerGameMangoHudController",
    "ProfilesController",
    "ProtonDbController",
    "ProtonLogController",
    "ProtontricksController",
    "SavesController",
    "ScopeBuddyController",
    "ScopeBuddyEnvvarsController",
    "SoundController",
    "SystemController",
    "ThemeController",
]

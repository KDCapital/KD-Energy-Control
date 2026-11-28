"""Start de HEMS-container: configuratie laden, database openen, API starten."""

from __future__ import annotations

import logging
import logging.handlers
import sys

import uvicorn

from .api.app import create_app
from .config import Settings, apply_ha_options, load_config, save_config
from .core.ledger import LedgerStore
from .runtime.engine import HemsRuntime
from .storage.database import Database


def configure_logging(settings: Settings) -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        log_path = settings.data_dir / "logs" / "hems.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=3))
    except OSError:
        pass
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


def main() -> None:
    settings = Settings()
    settings.ensure_directories()

    config_path = settings.resolved_config_file
    config_exists = config_path.exists()
    config = load_config(config_path)
    options_text = ""
    options: dict[str, object] = {}
    if settings.options_file is not None and settings.options_file.exists():
        try:
            import json

            options_text = settings.options_file.read_text(encoding="utf-8")
            options = json.loads(options_text)
        except (OSError, ValueError):
            options = {}
        if options.get("auth_token"):
            settings.auth_token = str(options["auth_token"])
        if options.get("log_level"):
            settings.log_level = str(options["log_level"]).upper()

    configure_logging(settings)
    logger = logging.getLogger("hems")

    # HA-opties zijn de bron van waarheid bij de eerste start en wanneer de
    # gebruiker ze in de Supervisor-UI wijzigt. Anders blijven UI-wijzigingen
    # in /data/config.json behouden na een herstart.
    applied_marker = settings.data_dir / "options.applied.json"
    options_changed = False
    if options:
        try:
            options_changed = not applied_marker.exists() or applied_marker.read_text(encoding="utf-8") != options_text
        except OSError:
            options_changed = True
        if options_changed:
            config = apply_ha_options(config, settings.options_file)  # type: ignore[arg-type]
            try:
                applied_marker.write_text(options_text, encoding="utf-8")
            except OSError:
                logger.warning("Marker voor HA-opties opslaan mislukt", exc_info=True)
            logger.info("Home Assistant App-opties toegepast")
    if settings.demo is not None:
        for adapter in config.adapters:
            if adapter.type == "simulator":
                adapter.enabled = settings.demo
    if not config_exists or options_changed:
        try:
            save_config(config, config_path)
        except OSError:
            logger.warning("Configuratie opslaan mislukt", exc_info=True)

    store = LedgerStore(Database(settings.resolved_database_url))
    runtime = HemsRuntime(settings, config, store)
    app = create_app(runtime, settings, store)
    logger.info(
        "KD Energy Control v%s start op %s:%s (config=%s, db=%s)",
        settings.version,
        settings.host,
        settings.port,
        config_path,
        settings.resolved_database_url.split("@")[-1],
    )
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=True,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()

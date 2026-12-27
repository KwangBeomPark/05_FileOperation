from __future__ import annotations

import ctypes
import logging
import multiprocessing
import os
import sys
import traceback

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_PATH = os.path.join(PROJECT_ROOT, "src")
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
if SRC_PATH not in sys.path:
    sys.path.insert(0, SRC_PATH)

# In a frozen build, child probe processes must be diverted before importing
# Qt and constructing any desktop objects.
if __name__ == "__main__":
    multiprocessing.freeze_support()

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

from src.app_identity import WINDOWS_APP_ID, asset_path
from src.ui.main_window import MainWindow, app_stylesheet, create_dark_palette
from src.ui.single_instance import SingleInstanceController
from src.utils.logger import setup_logger

SINGLE_INSTANCE_NAME = WINDOWS_APP_ID


def parse_startup_arguments(argv):
    """Remove FileOps-specific switches before passing arguments to Qt."""
    start_in_tray = "--tray" in argv[1:]
    qt_argv = [argv[0], *(arg for arg in argv[1:] if arg not in ("--tray", "--headless-run"))]
    return qt_argv, start_in_tray

def run_headless(config_path: str | None = None) -> int:
    """Execute configured integrated tasks headlessly without displaying GUI."""
    from src.core.sync_manager import (
        DEFAULT_ARCHIVE_FOLDER_NAME,
        DEFAULT_EXCLUDE_PATTERNS,
    )
    from src.core.task_contracts import (
        OcrRunConfig,
        RunPlan,
        SyncGroupConfig,
        SyncRunConfig,
        TaskStep,
    )
    from src.core.task_runner import RunnerCallbacks, TaskRunner
    from src.utils.config_manager import ConfigManager
    from src.utils.logger import get_logger

    logger = get_logger()
    logger.info("Starting FileOps Hub in Headless CLI mode.")
    config = ConfigManager(config_path) if config_path else ConfigManager()

    configs = {}
    sync_groups_data = config.get("sync_groups", [])
    valid_groups = [g for g in sync_groups_data if len(g.get("folders", [])) >= 2]
    if valid_groups:
        configs[TaskStep.SYNC] = SyncRunConfig(
            sync_groups=[
                SyncGroupConfig(
                    name=g.get("name", "Group"),
                    folders=g.get("folders", []),
                    move_to_deleted=bool(g.get("move_to_deleted", True)),
                    archive_folder_name=str(g.get("archive_folder_name") or DEFAULT_ARCHIVE_FOLDER_NAME),
                    exclude_patterns=list(g.get("exclude_patterns", DEFAULT_EXCLUDE_PATTERNS)),
                    include_subfolders=bool(g.get("include_subfolders", False)),
                    sync_mode=str(g.get("sync_mode", "two_way")),
                    date_latest_only=bool(g.get("date_latest_only", False)),
                    date_archive_mode=str(g.get("date_archive_mode", "folder")),
                )
                for g in valid_groups
            ]
        )

    ocr_rule_mode = str(config.get("ocr_rule_mode", "promotion") or "promotion")
    custom_pattern = str(config.get("ocr_custom_pattern", "") or "")
    rename_template = str(config.get("ocr_rename_template", "{match}") or "{match}")
    export_txt = bool(config.get("ocr_export_txt", False))
    ocr_images = list(config.get("ocr_image_paths", []))
    chain_outputs = bool(config.get("task_chain_outputs", False))
    if ocr_images or chain_outputs:
        configs[TaskStep.OCR] = OcrRunConfig(
            image_paths=ocr_images,
            rule_mode=ocr_rule_mode,
            custom_pattern=custom_pattern,
            rename_template=rename_template,
            export_txt=export_txt,
        )

    enabled_steps_values = config.get("task_enabled_steps", [TaskStep.SYNC.value])
    if not isinstance(enabled_steps_values, list):
        enabled_steps_values = [TaskStep.SYNC.value]
    enabled_steps = []
    for val in enabled_steps_values:
        try:
            step = TaskStep(val)
        except ValueError:
            continue
        if step in configs and step not in enabled_steps:
            enabled_steps.append(step)

    # RunPlan.active_steps appends every config missing from step_order, so pass
    # only the enabled steps' configs or disabled features would run anyway.
    plan = RunPlan(
        configs={step: configs[step] for step in enabled_steps},
        step_order=enabled_steps,
        chain_outputs=chain_outputs,
    )

    runner = TaskRunner(config, plan)
    callbacks = RunnerCallbacks(
        log=lambda msg: print(msg, flush=True),
        step_progress=lambda cur, tot, msg: print(f"[{cur}/{tot}] {msg}", flush=True),
    )
    report = runner.run(callbacks)
    print("\n" + report.report_body)
    return 0 if report.overall_success else 1

def show_fatal_error(summary: str, details: str) -> None:
    """Report startup failures even when the Qt window could not be constructed."""
    message = f"{summary}\n\nCheck the log file for details.\n{details}"
    try:
        QMessageBox.critical(None, "FileOps Hub Startup Error", message)
    except Exception:  # noqa: BLE001 - Qt can fail before its event loop starts; use the native fallback.
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, message, "FileOps Hub Startup Error", 0x10)

def handle_unhandled_exception(exc_type, exc_value, exc_traceback) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    details = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    logging.getLogger(__name__).critical("Unhandled application exception:\n%s", details)
    show_fatal_error("The application cannot continue because of an unexpected error.", str(exc_value))

def main() -> int:
    setup_logger()
    sys.excepthook = handle_unhandled_exception

    if "--headless-run" in sys.argv:
        return run_headless()

    if sys.platform == "win32":
        try:
            myappid = WINDOWS_APP_ID
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception as exc:  # noqa: BLE001 - Windows integration is optional at startup.
            logging.getLogger(__name__).debug("Could not set Windows app ID: %s", exc)

    try:
        qt_argv, start_in_tray = parse_startup_arguments(sys.argv)
        app = QApplication(qt_argv)
        instance_controller = SingleInstanceController.acquire(
            SINGLE_INSTANCE_NAME,
            show_existing=not start_in_tray,
        )
        if instance_controller is None:
            return 0

        icon_path = asset_path("icon.ico")
        app_icon = QIcon()
        if os.path.exists(icon_path):
            app_icon = QIcon(str(icon_path))
            app.setWindowIcon(app_icon)

        app.setStyle("Fusion")
        app.setPalette(create_dark_palette())
        app.setStyleSheet(app_stylesheet())
        window = MainWindow()
        instance_controller.activation_requested.connect(window.show_from_tray)
        if not app_icon.isNull():
            # QApplication 상속에만 의존하지 않고 각 Windows 표면에 명시적으로 적용합니다.
            window.setWindowIcon(app_icon)
            if window.tray_icon:
                window.tray_icon.setIcon(app_icon)
        if start_in_tray and window.tray_icon and window.tray_icon.isVisible():
            window.hide()
        else:
            window.show()
        exit_code = app.exec()
        instance_controller.close()
        return exit_code
    except Exception as exc:  # noqa: BLE001 - top-level UI boundary reports unexpected startup failures.
        details = traceback.format_exc()
        logging.getLogger(__name__).critical("Application startup failed:\n%s", details)
        show_fatal_error("The application could not be started.", str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

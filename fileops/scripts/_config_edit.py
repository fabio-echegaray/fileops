import configparser
from pathlib import Path
from typing import Callable, Optional

import pandas as pd
import typer
from openpyxl import Workbook, load_workbook
from typing_extensions import Annotated

from fileops.export.config import build_config_list
from fileops.logger import get_logger
from fileops.pathutils import guess_date_in_path
from fileops.scripts._config_latex_table import create_latex_table
from fileops.scripts._config_map import _cell, build_config_map
from fileops.scripts._utils import read_summary_base, write_summary_base
from fileops.scripts._schema import (
    CFG_CONTENT_SCHEMA_VERSION,
    SCHEMA_CFG_CONTENT,
    set_workbook_schema,
)

log = get_logger(name='config_edit')


def generate_config_content(
        ini_path: Annotated[Path, typer.Argument(help="Path where config files are")],
        cfg_file_path: Annotated[Path, typer.Argument(help="Name of the file for the content of configuration files")],
        with_latex_table: Annotated[
            bool, typer.Option(help="Create a latex table with links to the output files")] = True,
        relative_to: Annotated[
            Path, typer.Option(help="Set to base where all relative image paths should be resolved to.")] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
):
    """
    Create a summary of the content of config files.

    The workbook carries the ``Content`` sheet (one row per MOVIE header) and
    the ``Configs`` registry (one row per config file). *relative_to* is
    threaded into both so their ``image_path`` matches the base used by the
    summary and config-file flows.
    """
    if progress_callback is not None:
        progress_callback(0, 0, "Reading configuration files...")
    df_cfg = build_config_list(ini_path, relative_to=relative_to,
                               progress_callback=progress_callback)
    df_cfg = guess_date_in_path(df_cfg, date_col_name="session_fld")
    df_cfg = df_cfg.sort_values(by="cfg_path")
    df_map = build_config_map(ini_path, relative_to=relative_to)
    if progress_callback is not None:
        progress_callback(0, 0, "Saving configuration content spreadsheet...")
    # the workbook is rewritten from scratch: keep the base recorded by an earlier run
    base = relative_to if relative_to is not None else (
        read_summary_base(cfg_file_path) if Path(cfg_file_path).exists() else None)
    with pd.ExcelWriter(cfg_file_path, engine="openpyxl") as writer:
        df_cfg.to_excel(writer, sheet_name="Content", index=False)
        df_map.to_excel(writer, sheet_name="Configs", index=False)
        for sheet in writer.sheets.values():
            sheet.freeze_panes = "A2"
        write_summary_base(writer.book, base)
        set_workbook_schema(writer.book, SCHEMA_CFG_CONTENT, CFG_CONTENT_SCHEMA_VERSION)

    if with_latex_table:
        create_latex_table(cfg_file_path.parent / "cfg_table", df_cfg)


def _content_sheet_is_empty(content_path: Path) -> bool:
    if not Path(content_path).exists():
        return True
    try:
        return pd.read_excel(content_path, sheet_name="Content").empty
    except (ValueError, KeyError):
        return True


def refresh_config_content(
        ini_path: Path,
        content_path: Path,
        relative_to: Optional[Path] = None,
        only_if_empty: bool = False,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> bool:
    """Rewrite only the ``Content`` sheet of *content_path* from the config files in *ini_path*.

    Unlike generate_config_content(), the ``Configs`` registry (including its blank
    candidate rows), the ``Settings`` sheet and the schema stamp are left untouched,
    so this is safe to call after an update.

    Parameters
    ----------
    ini_path: Path,
        path where media files are located
    content_path: Path,
        path of excel spreadsheet
    relative_to: Path, optional
        base path to calculate relative paths of media files
    only_if_empty: bool, optional
        does not modify the sheet if it has rows (so pending user edits are never overwritten)
    progress_callback: Callable, optional
        optional function to be called on progress iteration

    Returns
    ----------
    bool
        Returns True when the sheet was rewritten.
    """
    content_path = Path(content_path)
    if only_if_empty and not _content_sheet_is_empty(content_path):
        return False
    if progress_callback is not None:
        progress_callback(0, 0, "Refreshing the content sheet...")
    df_cfg = build_config_list(ini_path, relative_to=relative_to, progress_callback=progress_callback)
    if df_cfg is None or df_cfg.empty:
        return False
    df_cfg = guess_date_in_path(df_cfg, date_col_name="session_fld").sort_values(by="cfg_path")

    if content_path.exists():
        book = load_workbook(content_path)
    else:
        book = Workbook()
        book.remove(book.active)
        set_workbook_schema(book, SCHEMA_CFG_CONTENT, CFG_CONTENT_SCHEMA_VERSION)
    if "Content" in book.sheetnames:
        del book["Content"]
    ws = book.create_sheet("Content", 0)
    ws.freeze_panes = "A2"
    ws.append(list(df_cfg.columns))
    for _, row in df_cfg.iterrows():
        ws.append([_cell(v.as_posix() if isinstance(v, Path) else v) for v in row.tolist()])
    book.save(content_path)
    return True


def generate_config_content_cli(
        ini_path: Annotated[Path, typer.Argument(help="Path where config files are")],
        cfg_file_path: Annotated[Path, typer.Argument(help="Name of the file for the content of configuration files")],
        with_latex_table: Annotated[
            bool, typer.Option(help="Create a latex table with links to the output files")] = True,
        relative_to: Annotated[
            Path, typer.Option(help="Set to base where all relative image paths should be resolved to.")] = None,
):
    """
    Create a summary of the content of config files
    """
    generate_config_content(ini_path, cfg_file_path, with_latex_table=with_latex_table,
                            relative_to=relative_to)


def _select_movie_section(cfgm: configparser.ConfigParser, movie_name: str) -> Optional[str]:
    """Pick the MOVIE section to edit when a config has several.

    A config file may define more than one MOVIE section; the Content sheet has
    one row per MOVIE header, keyed by the ``movie_name`` (the MOVIE filename
    field). With several sections the row must match exactly one of them by
    filename; otherwise a ValueError is raised rather than guessing, since
    writing to the wrong section cross-contaminates title/description.
    """
    sections = [s for s in cfgm.sections() if s[:5].upper() == "MOVIE"]
    if not sections:
        return None
    if len(sections) == 1:
        return sections[0]
    matches = [s for s in sections if cfgm.get(s, "filename", fallback="") == movie_name]
    if len(matches) == 1:
        return matches[0]
    reason = "no MOVIE section" if not matches else "several MOVIE sections"
    raise ValueError(f"{reason} with filename {movie_name!r} among {sections}")


def edit_config_content(
        cfg_file_path: Annotated[Path, typer.Argument(help="Name of the file for the content of configuration files")],
):
    """
    Update config files based on the content of input spreadsheet file
    """
    cdf = pd.read_excel(cfg_file_path, sheet_name="Content").fillna("")

    for ix, row in cdf.iterrows():
        cfg = None
        try:
            path = row["cfg_path"]
            if len(path) == 0:
                continue
            cfg_path = Path(path)
            if not cfg_path.is_absolute():
                cfg_path = cfg_file_path.parent / cfg_path
            if not cfg_path.exists() or not cfg_path.is_file():
                log.warning(f"file {cfg_path} does not exist, skipping.")
            else:
                cfg = True

        except FileNotFoundError as e:
            import traceback
            log.error(e)
            log.error(traceback.format_exc())
        except Exception as e:
            import traceback
            log.error(e)
            log.error(traceback.format_exc())

        if cfg:
            cfgm = configparser.ConfigParser()
            with open(cfg_path, encoding="utf-8", errors="surrogateescape") as configfile:
                cfgm.read_file(configfile)

            # Update section DATA
            if "DATA" in cfgm:
                cfgm.set("DATA", "image", row["image_path"].replace('%', '%%'))

            # Update section MOVIE
            try:
                section = _select_movie_section(cfgm, row.get("movie_name", ""))
            except ValueError as e:
                log.error(f"{cfg_path}: cannot map row {ix} to a MOVIE section ({e}); "
                          f"MOVIE fields of this row were not written.")
                section = None
            if section is not None:
                cfgm.set(section, "title", row["title"].replace('%', '%%'))
                cfgm.set(section, "description", row["description"].replace('%', '%%'))
                cfgm.set(section, "fps", str(row["fps"]))
                cfgm.set(section, "layout", row["layout"])
                cfgm.set(section, "zstack", row["z_projection"])
                cfgm.set(section, "filename", row["movie_name"])
                cfgm.set(section, "bitrate", row["bitrate"])
            with open(cfg_path, "w", encoding="utf-8", errors="surrogateescape") as configfile:
                cfgm.write(configfile)
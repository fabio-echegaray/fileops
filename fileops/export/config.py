import configparser
import copy
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Dict, Union, Callable, Optional
from typing import NamedTuple

import pandas as pd
from pytrackmate import trackmate_peak_import
from roifile import ImagejRoi

import fileops
from fileops.export.config_channel_section import update_channel_config_with_section_overrides
from fileops.export.config_data_section import read_data_section
from fileops.export.config_sections import process_overrides_of_section, read_defaults_into_cfg, read_cfg_into
from fileops.image import ImageFile
from fileops.logger import get_logger
from fileops.pathutils import ensure_dir
from fileops.plugins import HeaderReaderPlugin

log = get_logger(name='export')


# ----------------------------------------------------------------------------------------------------------------------
#  routines for handling of configuration files
# ----------------------------------------------------------------------------------------------------------------------
class ConfigCopyright(NamedTuple):
    author: str
    license: str
    license_file: Path | None


class ConfigVolume(NamedTuple):
    header: str
    configfile: Path
    series: int
    frames: List[int]
    channels: List[int]
    zstack: List[int]
    image_file: Union[ImageFile, None]
    roi: ImagejRoi
    crop: ImagejRoi | List[ImagejRoi]
    um_per_z: float
    filename: str


class ConfigProjection(NamedTuple):
    header: str
    configfile: Path
    series: int
    frames: List[int]
    channels: List[int]
    zstacks: List[int]
    zstack_fn: str
    image_file: Union[ImageFile, None]
    roi: ImagejRoi
    bleach_correction: bool
    filename: str


class ConfigTrack(NamedTuple):
    header: str
    title: str
    configfile: Path
    track_df: pd.DataFrame
    store_path: Path


@dataclass
class ExportConfig:
    config_file: configparser.ConfigParser
    image_file: ImageFile
    path: Union[Path, None]
    name: Union[str, None]
    tracks: List[ConfigTrack]
    projections: List[ConfigProjection]
    copyright: ConfigCopyright


# ----------------------------------------------------------------------------------------------------------------------
#  routines for reading configuration files and headers
# ----------------------------------------------------------------------------------------------------------------------
def read_config(cfg_path: Path, with_root_path: Path | None = None,
                defaults_file: Path | list[Path] | None = None) -> ExportConfig:
    cfg_path = cfg_path.absolute()
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file {cfg_path} does not exist!")
    cfg = configparser.ConfigParser()
    if defaults_file is not None:
        read_defaults_into_cfg(cfg, defaults_file)
    read_cfg_into(cfg, cfg_path)

    if "DATA" not in cfg:
        raise SyntaxError(f"No header DATA in file {cfg_path}.")

    cfg, img_file, param_override, roi = read_data_section(cfg_path, with_root_path=with_root_path,
                                                           defaults_file=defaults_file)
    cfg_copyright = read_config_copyright(cfg_path, cfg)
    cfg_projections = read_config_projections(cfg_path, cfg, img_file, param_override, roi)
    cfg_tracks = read_config_tracks(cfg_path, cfg)

    exp_config = ExportConfig(
        config_file=cfg,
        image_file=img_file,
        path=cfg_path.parent,
        name=cfg_path.name,
        tracks=cfg_tracks,
        projections=cfg_projections,
        copyright=cfg_copyright
    )

    for p in fileops.config_type_plugins:
        # log.debug(f"Checking {p.name}")
        t_name = p.name
        header_reader_name = f"{t_name}_header_reader"
        for h in fileops.header_reader_plugins:
            if h.name == header_reader_name:
                # log.debug(f"Loading {header_reader_name}")
                clz = h.load()
                if not issubclass(clz, HeaderReaderPlugin):
                    continue
                # reuse the data-section objects loaded above so the media file
                # is not opened/read again per plugin instance
                cinst = clz(cfg_path, root_path=with_root_path,
                            cfg=cfg, img_file=img_file, param_override=param_override, roi=roi,
                            defaults_file=defaults_file)
                if cinst.has_valid_header():
                    attr_name = t_name + "s"
                    if hasattr(exp_config, attr_name):
                        attr = getattr(exp_config, attr_name)
                        if type(attr) is not List:
                            raise ValueError
                        setattr(exp_config, attr_name, attr + cinst.process())
                    else:
                        setattr(exp_config, attr_name, cinst.process())

    return exp_config


def read_config_copyright(cfg_path, cfg) -> ConfigCopyright | None:
    panel_copyright = [s for s in cfg.sections() if s.startswith("COPYRIGHT")]
    if len(panel_copyright) == 0:
        log.warning(f"No headers with name COPYRIGHT in file {cfg_path}.")
        return None
    elif len(panel_copyright) > 1:
        log.warning(f"Too many headers with name COPYRIGHT in file {cfg_path}.")
        return None

    # process COPYRIGHT section
    cp = cfg["COPYRIGHT"]

    return ConfigCopyright(
        author=cp["author"] if "author" in cp else "author unknown",
        license=cp["license"] if "license" in cp else "all rights reserved" if "author" in cp else "public domain",
        license_file=Path(cp["license_file"]) if "license_file" in cp else None
    )


def read_config_tracks(cfg_path, cfg) -> List[ConfigTrack]:
    panel_tracks = [s for s in cfg.sections() if s.startswith("TRACKMATE")]
    if len(panel_tracks) == 0:
        log.warning(f"No headers with name TRACKMATE in file {cfg_path}.")
        return []

    # process TRACK sections
    panel_def = list()
    for pan in panel_tracks:
        trk_path = Path(cfg[pan]["path"])
        if not trk_path.is_absolute():
            trk_path = cfg_path.parent / trk_path

        trk = trackmate_peak_import(trk_path, get_tracks=True)
        trk.rename(columns={'x': 'x_um', 'y': 'y_um'}, inplace=True)
        trk["frame"] = trk["t"].astype(int)
        trk["track_id"] = trk["label"]
        trk["track_name"] = trk["label"].apply(lambda lbl: f"track_{int(lbl):04d}")
        panel_def.append(ConfigTrack(
            header=pan,
            configfile=cfg_path,
            store_path=cfg_path,
            title=f"trackmate file {trk_path}",
            track_df=trk
        ))
    return panel_def


def read_config_projections(cfg_path, cfg, img_file, param_override, roi) -> List[ConfigProjection]:
    sec_projections = [s for s in cfg.sections() if s.startswith("PROJECTION")]
    if len(sec_projections) == 0:
        log.warning(f"No headers with name PROJECTION in file {cfg_path}.")
        return []

    # process PROJECTION sections
    prj_def = list()
    for prj in sec_projections:
        sec_param_override = process_overrides_of_section(cfg[prj], copy.deepcopy(param_override), img_file)
        sec_param_override = update_channel_config_with_section_overrides(sec_param_override, cfg[prj])

        prj_def.append(ConfigProjection(
            header=prj,
            configfile=cfg_path,
            series=img_file.series,
            frames=sec_param_override.frames,
            channels=sec_param_override.channels,
            zstacks=sec_param_override.zstacks,
            zstack_fn=cfg[prj]["zstack_fn"] if "zstack_fn" in cfg[prj] else "all-max",
            image_file=img_file,
            roi=roi,
            bleach_correction=cfg[prj]["bleach_correction"]
            if "bleach_correction" in cfg[prj] and cfg[prj]["bleach_correction"] == "yes" else False,
            filename=cfg[prj]["filename"] if "filename" in cfg[prj] else "no_filename_given"
        ))
    return prj_def


_rowcol_dict = {
    "channel":  "channel",
    "channels": "channel",
    "frame":    "frame",
    "frames":   "frame"
}


# ----------------------------------------------------------------------------------------------------------------------
#  routines for checking if the output of configuration files exists
# ----------------------------------------------------------------------------------------------------------------------
def check_if_output_files_are_created(cfg_path: Path, with_root_path: Path | None = None,
                                      defaults_file: Path | list[Path] | None = None) -> Dict:
    out = {"none": False}  # return object is a dictionary of all headers and a boolean value
    cfg_path = cfg_path.absolute()
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file {cfg_path} does not exist!")
    cfg = configparser.ConfigParser()
    if defaults_file is not None:
        read_defaults_into_cfg(cfg, defaults_file)
    read_cfg_into(cfg, cfg_path)

    headers = [s for s in cfg.sections() if s.upper().startswith("PROJECTION")]
    if len(headers) == 0:
        log.warning(f"No headers with name PROJECTION to check in file {cfg_path}.")
    else:
        # process PROJECTION sections
        _out = {mvh: False for mvh in headers}
        for mov in headers:
            if "filename" in cfg[mov]:
                out_path = Path(cfg[mov]["filename"])
                if out_path.exists():
                    out[mov] = True
        out.update(_out)  # add new headers

    # check plugins
    for p in fileops.config_type_plugins:
        # log.debug(f"Checking {p.name}")
        t_name = p.name
        header_reader_name = f"{t_name}_header_reader"
        for h in fileops.header_reader_plugins:
            if h.name == header_reader_name:
                # log.debug(f"Loading {header_reader_name}")
                clz = h.load()
                if not issubclass(clz, HeaderReaderPlugin):
                    continue
                # reuse the config parsed above so the file is not read per plugin instance
                cinst = clz(cfg_path, root_path=with_root_path, cfg=cfg, defaults_file=defaults_file)
                if cinst.has_valid_header():
                    out.update(cinst.header_output_file_exist())

    out.pop("none")
    return out


# ----------------------------------------------------------------------------------------------------------------------
#  routines for creating configuration files and lists of them thereof
# ----------------------------------------------------------------------------------------------------------------------
def create_cfg_file(path: Path, contents: Dict):
    ensure_dir(path.parent)

    config = configparser.ConfigParser()
    config.update(contents)
    with open(path, "w") as configfile:
        config.write(configfile)


def search_config_files(ini_path: Path) -> List[Path]:
    out = []
    for root, directories, filenames in os.walk(ini_path):
        # never descend into hidden folders (e.g. .venv, .git): they can hold
        # unrelated *.cfg files that are not MovieRender configurations
        directories[:] = [d for d in directories if not d.startswith(".")]
        for file in filenames:
            path = Path(root) / file
            if os.path.isfile(path) and path.suffix == ".cfg" and not path.name.startswith("._"):
                out.append(path)
    return sorted(out)


DEFAULT_DEFAULTS_FILE = "defaults.cfg"


def find_default_files(cfg_path: Path, root_defaults: Optional[Path] = None,
                       stop_at: Optional[Path] = None) \
        -> Optional[Union[Path, List[Path]]]:
    """Collect ``defaults.cfg`` files that apply to *cfg_path*, closest first.

    The walk starts in the configuration file's folder and moves up through its
    ancestors, collecting every ``defaults.cfg`` (nearest = highest priority).
    It stops at *stop_at* when given (inclusive; intended to be the config
    root), otherwise it continues to the filesystem root — matching the
    renderer's behaviour of walking up to (and above) the working directory.

    *root_defaults*, when given, is appended as the lowest-priority entry
    (the renderer's explicit ``--defaults-file``), unless it was already found
    on the ancestor chain.

    Returns ``None`` when nothing applies, a single ``Path`` when only one file
    is found, or a ``list`` of paths otherwise (closest first). The config file
    itself and missing files are never returned.
    """
    cfg_abs = Path(cfg_path).absolute()
    stop_abs = Path(stop_at).absolute() if stop_at is not None else None
    found: List[Path] = []
    seen = set()
    current = cfg_abs.parent
    while True:
        candidate = (current / DEFAULT_DEFAULTS_FILE).absolute()
        if candidate not in seen and candidate != cfg_abs and candidate.is_file():
            found.append(candidate)
            seen.add(candidate)
        if stop_abs is not None and current == stop_abs:
            break
        if current == current.parent:
            break
        current = current.parent

    if root_defaults is not None:
        abs_root = Path(root_defaults).absolute()
        if abs_root not in seen and abs_root.is_file():
            found.append(abs_root)
            seen.add(abs_root)

    if len(found) == 0:
        return None
    if len(found) == 1:
        return found[0]
    return found


def _read_cfg_file(cfg_path, defaults_file: Optional[Union[Path, List[Path]]] = None) \
        -> configparser.ConfigParser:
    if not cfg_path.exists():
        raise FileNotFoundError
    cfg = configparser.ConfigParser()
    if defaults_file:
        read_defaults_into_cfg(cfg, defaults_file)
    read_cfg_into(cfg, cfg_path)
    return cfg


def _resolve_image_path(img_path: Path, relative_to: Path = None) -> str:
    """Resolve an image path stored in a configuration file.

    The stored image path is rendered exactly as written: absolute paths stay
    absolute, relative ones stay relative, so neither depends on the process
    working directory. When a user-provided base is supplied, relative paths
    are resolved against it while absolute paths are left untouched.
    """
    if img_path.is_absolute():
        return img_path.as_posix()
    if relative_to is not None:
        return _rebase_relative_image(img_path, Path(relative_to)).as_posix()
    return img_path.as_posix()


def _rebase_relative_image(img_path: Path, base: Path) -> Path:
    """Resolve a relative image path against *base*, tolerating a config written for another base.

    Config files made when the user worked from a parent folder hold paths such as
    ``<base name>/day/dish/x.nd2``. Joining those onto the base duplicates a folder
    (``<base>/<base name>/day/...``) and the registry would never match the media
    of the summary. So when the joined path is not on disk, the closest ancestor of
    *base* that makes the image exist is used; failing that (e.g. the drive is not
    mounted), the ancestor whose name is the first component of the path.
    """
    joined = base / img_path
    if joined.exists():
        return joined
    for ancestor in base.parents:
        if (ancestor / img_path).exists():
            return ancestor / img_path
    if img_path.parts:
        for ancestor in [base, *base.parents]:
            if ancestor.name == img_path.parts[0]:
                return ancestor.parent / img_path
    return joined


def _config_row(cfg, f: Path, img_path: Path, relative_to: Path,
                movie_fields: dict | None = None) -> dict:
    """Build one row of the config list for a configuration file.

    The row carries the fields shared by every config file; when *movie_fields*
    is given (a MOVIE section exists) its values override the movie defaults.
    """
    row = {
        "cfg_path":       f.as_posix(),
        "movie_name":     "",
        "image_filename": img_path.name,
        "image_path":     _resolve_image_path(img_path, relative_to),
        "output_path":    None,
        "image_series":   int(cfg["DATA"]["series"] if "series" in cfg["DATA"] else 0),
        "session_fld":    img_path.parent.parent.name,
        "img_fld":        img_path.parent.name,
        "title":          "",
        "description":    "",
        "bitrate":        "500k",
        "t_collection":   None,
        "t_incubation":   None,
        "fps":            10,
        "layout":         "twoch-comp",
        "z_projection":   "all-max",
    }
    if movie_fields:
        row.update(movie_fields)
    return row


def build_config_list(ini_path: Path,
                      relative_to: Path = None,
                      progress_callback: Optional[Callable[[int, int, str], None]] = None) -> pd.DataFrame:
    cfg_files = search_config_files(ini_path)
    dfl = list()
    for ix, f in enumerate(cfg_files):
        if progress_callback is not None:
            progress_callback(ix + 1, len(cfg_files), f"Reading configuration file {f.name} ({ix + 1}/{len(cfg_files)})")
        # defaults files carry shared/upstream data and are layered into the
        # config files that need them; they are never registry entries.
        if f.name == DEFAULT_DEFAULTS_FILE:
            continue
        log.debug(f"reading config file {f}")
        try:
            cfg = _read_cfg_file(f, defaults_file=find_default_files(f, stop_at=ini_path))
        except (UnicodeDecodeError, configparser.Error):
            # skip files that are not valid configuration files (e.g. a .cfg
            # that belongs to some unrelated package inside the scanned tree)
            continue

        # the following code extracts time of collection and incubation.
        # However, it is not complete and lacks some use cases.
        inc_m = None

        # iterate through sections starting with "MOVIE"
        headers = [s for s in cfg.sections() if s[:5].upper() == "MOVIE"]
        for mov in headers:
            out_name = (f.parent / (cfg[mov]["filename"] + ".mp4")) if "filename" in cfg[mov] else None

            col = re.search(r'([0-9]+)hr collection', cfg[mov]["description"])
            inc = re.search(r'([0-9:]+)(hr)? incubation', cfg[mov]["description"])

            col_m = int(col.groups()[0]) * 60 if col else None
            if inc:
                if ":" in inc.groups()[0]:
                    hr, min = inc.groups()[0].split(":")
                    inc_m = int(hr) * 60 + int(min)
                else:
                    inc_m = int(inc.groups()[0]) * 60

            # now append the data collected
            img_path = Path(cfg["DATA"]["image"])
            dfl.append(_config_row(cfg, f, img_path, relative_to, movie_fields={
                "movie_name":     cfg[mov]["filename"] if "filename" in cfg[mov] else "",
                "output_path":    out_name,
                "title":          cfg[mov]["title"],
                "description":    cfg[mov]["description"],
                "bitrate":        cfg[mov]["bitrate"] if "bitrate" in cfg[mov] else "500k",
                "t_collection":   col_m,
                "t_incubation":   inc_m,
                "fps":            cfg[mov]["fps"] if "fps" in cfg[mov] else 10,
                "layout":         cfg[mov]["layout"] if "layout" in cfg[mov] else "twoch-comp",
                "z_projection":   cfg[mov]["z_projection"] if "z_projection" in cfg[mov] else "all-max",
            }))

        # config files with no MOVIE section are panel-only definitions; emit
        # one minimal row (defaults only) so the config folder still shows in
        # the summary (Files-Stills sheet). Files without an image reference
        # (e.g. channel defaults) are skipped.
        if not headers and "DATA" in cfg and "image" in cfg["DATA"]:
            img_path = Path(cfg["DATA"]["image"])
            dfl.append(_config_row(cfg, f, img_path, relative_to))

    df = pd.DataFrame(dfl)
    return df

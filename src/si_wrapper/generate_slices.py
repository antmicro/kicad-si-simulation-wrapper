"""Script that generates slices."""

import logging
import os
import sys
from typing import Any, Annotated, List, Dict
from pathlib import Path

import coloredlogs
import typer

from si_wrapper.config import NetInformation, PortConfig, Settings
from si_wrapper.pcbslicer import PCBSlice, const, netclass_list, PortPad

logger = logging.getLogger(__name__)
app = typer.Typer()


def setup_logging(debug: bool) -> None:
    """Set up logging based on command line arguments."""
    level = logging.INFO

    if debug:
        level = logging.DEBUG

    if level == logging.DEBUG:
        coloredlogs.install(
            fmt="[%(asctime)s][%(name)s:%(lineno)d][%(levelname).4s] %(message)s",
            datefmt="%H:%M:%S",
            level=level,
        )
    else:
        coloredlogs.install(
            fmt="[%(asctime)s][%(levelname).4s] %(message)s",
            datefmt="%H:%M:%S",
            level=level,
        )


def get_pcb_path() -> Any:
    """Check if file with .kicad_pcb extension exists in current folder."""
    for file in os.listdir():
        if file.endswith(const.PCB_EXTENSION):
            return os.path.join(os.getcwd(), file)
    return None


def create_output_path(net_name: str) -> tuple[str, str]:
    """Create dedicated folder/file for given path."""
    out_dir = f"{const.OUTPUT_DIR_PATH}/{net_name}"
    out_file = f"{net_name}{const.PCB_EXTENSION}"
    if not os.path.exists(out_dir):
        os.makedirs(out_dir)
    open(os.path.join(out_dir, out_file), "w")

    return out_dir, out_file


def check_diffs(
    indexes: list, first_net_ports: list | None = None, second_net_ports: list | None = None
) -> list:
    """Return the 4 TUT port indexes [start_p, stop_p, start_n, stop_n] of a diff pair.

    Exactly 4 ports: returned unchanged. More than 4 ports (e.g. a
    mid-branch stub pad kept as a probe port, 3 pads per leg): when the
    per-leg PortPad groups are supplied, select per leg the first
    (excite) port and the farthest other port from it; the remaining
    ports stay ordinary non-TUT probes. Farthest is measured on pad
    positions (Point.distance), not PortPad.distance, which returns
    inf across layers and would pick the first cross-layer pad instead
    of the farthest end of the leg. Fewer than 2 ports per leg, or a
    !=4 call without leg grouping: raise ValueError. Never emit the
    old [0, 0, 0, 0] sentinel -- downstream readers take it as four
    copies of port 0 and silently lose the other leg.
    """
    if len(indexes) == 4:
        return indexes
    if first_net_ports is None or second_net_ports is None or len(first_net_ports) < 2 or len(second_net_ports) < 2:
        raise ValueError(
            f"Differential net slice has {len(indexes)} Simulation Ports "
            f"({len(first_net_ports or [])}+{len(second_net_ports or [])} per leg); "
            "need >= 2 pads per leg. Edit *.kicad_pcb and simulation.json file."
        )

    def _select(leg: list) -> list:
        start = leg[0]  # first portpad per leg carries excite=True (see main)
        stop = max(leg[1:], key=lambda pp: start.position.distance(pp.position))
        return [start.idx - 1, stop.idx - 1]

    selected = _select(first_net_ports) + _select(second_net_ports)
    logger.warning(
        "Differential net slice has %s Simulation Ports; TUT roles %s, "
        "remaining ports stay non-TUT probes.",
        len(indexes),
        selected,
    )
    return selected


def get_ports_placement_info(first_net_ports: list, second_net_ports: list, is_diff: bool) -> tuple[str, str]:
    """Return information about placement of simulation ports."""
    first_net_info = ""
    second_net_info = ""

    if len(first_net_ports) > 2:
        first_net_info = (
            f"Too many ( {len(first_net_ports)} ) Simulation Ports on first net. Check it and fix if needed."
        )
    elif len(first_net_ports) < 2:
        first_net_info = f"Too few ( {len(first_net_ports)} ) Simulation Ports on first net. Check it and fix."
    else:
        first_net_info = "OK."

    if is_diff:
        if len(second_net_ports) > 2:
            second_net_info = (
                f"Too many ( {len(second_net_ports)} ) Simulation Ports on second net. Check it and fix if needed."
            )
        elif len(second_net_ports) < 2:
            second_net_info = f"Too few ( {len(second_net_ports)} ) Simulation Ports on second net. Check it and fix."
        else:
            second_net_info = "OK."
    else:
        second_net_info = " - "

    logger.warning(first_net_info)
    logger.warning(second_net_info)

    return first_net_info, second_net_info


@app.command("slice")
def main(
    config_file: Annotated[Path, typer.Option("--file", "-f", help="Path to settings file")] = Path("si-wrapper-cfg"),
    list_nets: Annotated[bool, typer.Option("--list", "-l", help="List Net classes with corresponding nets")] = False,
    debug: Annotated[bool, typer.Option("--debug", help="Increase logs verbosity")] = False,
) -> None:
    """Generate slices for chosen PCB."""
    setup_logging(debug)
    pcb_path = get_pcb_path()
    if pcb_path is None:
        logger.error("No .kicad_pcb file in current directory.")
        sys.exit()

    if list_nets:
        logger.info("Displaying Netclasses...")
        netclass_list(pcb_path)

    cfg_files = [config_file] if config_file.suffix == ".json" else list(config_file.glob("**/*.json"))
    for cfile in cfg_files:
        excite = [True, True]

        sp_index_1: List = []
        sp_index_2: List = []

        settings_path = str(cfile)
        settings = Settings(settings_path)

        logger.info("Loading Simulation Port footprint...")
        nets = settings.get_nets()
        pcb_slice = PCBSlice(pcb_path, nets)
        pcb_slice.check_netname()

        included_pads = settings.get_included_pads()
        excluded_pads = settings.get_excluded_pads()

        offset = settings.get_offset()
        net_name = Settings.get_filesystem_name(nets)
        dir_path, file_path = create_output_path(net_name)
        out_path = os.path.join(dir_path, file_path)

        # Get designated track or tracks
        des_net_1, des_net_2 = pcb_slice.get_des_tracks()

        # Get information about single selected line or for differential pairs - two lines
        net_length_1, net_width_1, net_start_pos_1, net_end_pos_1, net_impedance_1, diff_impedance, interface_name = (
            pcb_slice.get_selected_track_info(des_net_1)
        )

        is_diff = des_net_2 != []
        if is_diff:
            net_length_2, net_width_2, net_start_pos_2, net_end_pos_2, net_impedance_2, _, _ = (
                pcb_slice.get_selected_track_info(des_net_2)
            )
            logger.info("Differential tracks recognized")
        else:
            net_length_2, net_width_2, net_start_pos_2, net_end_pos_2, net_impedance_2 = (0, 0, [], [], 0)
            logger.info("Single track recognized")

        net_start_pos, net_end_pos = net_start_pos_1 + net_start_pos_2, net_end_pos_1 + net_end_pos_2

        logger.info("Gathering information about pads...")
        pads = pcb_slice.get_pads()

        # Get orientation of the track/s to place simulation ports
        logger.info("Checking tracks orientation...")
        portpads1 = pcb_slice.get_port_pads(pads, included_pads, excluded_pads, pcb_slice.netname[0])
        if is_diff:
            portpads2 = pcb_slice.get_port_pads(pads, included_pads, excluded_pads, pcb_slice.netname[1])

        # Creating config
        port_cfg = PortConfig(f"{dir_path}/{const.SIMULATION_J_CONFIG_PATH}")
        port_cfg.create_default_config(net_name, interface_name)

        # Create netinfo file
        net_info = NetInformation(f"{dir_path}/{const.NETINFO_J_PATH}")
        net_info.create_default()
        net_info.add_attributes(nets[0], net_length_1, net_width_1, net_impedance_1, is_diff)
        if is_diff is True:
            net_info.add_attributes(nets[1], net_length_2, net_width_2, net_impedance_2, is_diff)

        if is_diff:
            if len(portpads1) == 2 and len(portpads2) == 2:
                if portpads1[0].distance(portpads2[0]) > portpads1[0].distance(portpads2[1]):
                    # Ensure that excited ports of diff pair are next to each other (on the same trace side)
                    portpads1.reverse()
        sp_index_1 = pcb_slice.place_simulation_port(portpads1)
        if is_diff:
            sp_index_2 = pcb_slice.place_simulation_port(portpads2)

        port_index_list = []

        for pp in portpads1:
            port_cfg.add_port_pad(pcb_slice, pp, net_impedance_1, excite[0])
            port_index_list.append(pp.idx - 1)
            excite[0] = False

        if is_diff:
            for pp in portpads2:
                port_cfg.add_port_pad(pcb_slice, pp, net_impedance_2, excite[1])
                port_index_list.append(pp.idx - 1)
                excite[1] = False

            port_cfg.add_differential_pair(
                check_diffs(port_index_list, portpads1, portpads2), net_name, diff_impedance, interface_name
            )
        else:
            port_cfg.add_se_trace(port_index_list, net_name, interface_name)

        logger.info("Terminating Tracks...")
        pad_pos = pcb_slice.get_des_pads_points()
        sp_lumped_start = pcb_slice.static_sp_index
        terminate_tracks = pcb_slice.create_edge_cuts(net_start_pos + net_end_pos + pad_pos, offset)

        # Set and save simulation port terminators
        for i in range(len(terminate_tracks)):
            whole_track, sp_termination_layer, max_copper_layer_num = pcb_slice.get_whole_track(terminate_tracks[i])

            if sp_termination_layer < int(max_copper_layer_num / 2):
                plane = sp_termination_layer + 1
            else:
                plane = sp_termination_layer - 1

            net_length_3, net_width_3, _, _, net_impedance_3, _, _ = pcb_slice.get_selected_track_info(whole_track)
            logger.debug(
                f"Nets params: Length: {net_length_3} \
                | Width: {net_width_3} \
                | Impedance: {net_impedance_3} \
                | SP{i + sp_lumped_start} | Layer: {sp_termination_layer}"
            )
            port_cfg.add_simulation_port(
                i + sp_lumped_start,
                net_impedance_3,
                sp_termination_layer,
                False,
                extra={
                    "type": "lumped",
                    "width": net_width_3 / 1000,
                    "plane": plane,
                },
            )

        # Get information about other nets for placing simulation ports
        trs = pcb_slice.get_all_tracks()
        if len(trs) > 0:  # Check if exists any other
            other_pads = pcb_slice.get_other_pads()
            other_nets = {n.GetNetname(): n.GetNetClassName() for n in trs}
            portpads_other = pcb_slice.get_port_pads(other_pads, included_pads, excluded_pads, list(other_nets.keys()))

            _ = pcb_slice.place_simulation_port(portpads_other)
            for pp in portpads_other:
                port_cfg.add_port_pad(pcb_slice, pp, PCBSlice.get_netclass_impedance(other_nets[pp.net])[0], False)

        pp_grouped: Dict[str, List[PortPad]] = {}
        if len(trs) > 0:
            for pp in portpads_other:
                nn = Settings.get_filesystem_name([pp.net, ""])
                if nn not in pp_grouped:
                    pp_grouped[nn] = []
                pp_grouped[nn].append(pp)

        for nn, ppg in pp_grouped.items():
            ppg = list(sorted(ppg, key=lambda x: x.net))
            if len(ppg) != 4:
                continue

            if ppg[0].distance(ppg[2]) > ppg[0].distance(ppg[3]):
                # Ensure that excited ports of diff pair are next to each other (on the same trace side)
                ppg[0], ppg[1] = ppg[1], ppg[0]

            for track in pcb_slice.board.GetTracks():
                if track.GetNetname() == ppg[0].net:
                    net_impedance, diff_impedance = pcb_slice.get_netclass_impedance(track.GetNetClassName())
                    break
            port_cfg.add_differential_pair(check_diffs([p.idx - 1 for p in ppg]), nn, diff_impedance, None)

        pcb_slice.save_slice(out_path)

        info_port_plcmnt = get_ports_placement_info(sp_index_1, sp_index_2, des_net_2)
        print(f"{nets} | 1. {info_port_plcmnt[0]} | 2. {info_port_plcmnt[1]}")


if __name__ == "__main__":
    app()

import argparse
import json
import os
import re
import subprocess
import sys

# Regex to match ANSI escape sequences
ANSI_ESCAPE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
LEGEND_ENTRY_RE = re.compile(r'^(NIC\d+):\s*(\S+)')
C2C_ID_RE = re.compile(r'^C2C ID:\s*(\d+)', re.MULTILINE)


def strip_ansi(line):
    """Remove ANSI escape sequences from a line."""
    return ANSI_ESCAPE.sub('', line)


def check_ib_devices_up():
    """Return bad InfiniBand netdevs from ibdev2netdev output."""
    try:
        ib_out = subprocess.check_output(
            ['ibdev2netdev'], universal_newlines=True
        )
    except subprocess.CalledProcessError as e:
        print(f"Error running ibdev2netdev: {e}", file=sys.stderr)
        return None

    bad_lines = [line for line in ib_out.splitlines() if line.strip() and 'Up' not in line]
    if bad_lines:
        print(
            "Warning: InfiniBand device status check failed, "
            "continuing with Up NICs only:",
            file=sys.stderr,
        )
        for line in bad_lines:
            print(line, file=sys.stderr)

    return {
        match.group(1)
        for line in bad_lines
        for match in [re.match(r'^(\S+)\s+port\s+\d+\s+==>\s+\S+\s+\([^)]+\)$', line.strip())]
        if match
    }


def parse_legend(lines):
    """Extract NIC legend mappings from the lines."""
    try:
        start_idx = next(
            idx for idx, line in enumerate(lines)
            if line.strip().startswith('NIC Legend')
        )
    except StopIteration:
        return {}

    legend_map = {}
    for line in lines[start_idx + 1:]:
        text = line.strip()
        if not text:
            continue

        m = LEGEND_ENTRY_RE.match(text)
        if not m:
            break

        key, val = m.groups()
        legend_map[key] = val

    return legend_map


def parse_pix_connections(lines):
    """Parse lines to find the nearest NICs for each OAM.

    Distance priority (closest first): PIX < PXB < PHB < NODE < SYS.
    For each OAM, return all NICs sharing the minimum-distance connection type.
    """
    table_lines = []
    for line in lines:
        if not line.strip():
            break
        table_lines.append(line.rstrip('\n'))

    if not table_lines:
        return {}

    table = [row.split('\t') for row in table_lines]

    header_cells = table[0][1:]
    nic_col_indices = [i for i, name in enumerate(header_cells) if name.startswith('NIC')]

    distance_priority = ['PIX', 'PXB', 'PHB', 'NODE', 'SYS']

    pix_map = {}

    for row in table[1:]:
        oam_label = row[0]
        if not oam_label.startswith('OAM'):
            continue

        for conn_type in distance_priority:
            nearest_nics = [header_cells[i] for i in nic_col_indices if row[i+1] == conn_type]
            if nearest_nics:
                pix_map[oam_label] = nearest_nics
                break
        else:
            print(
                f"Warning: No NIC found for {oam_label} "
                f"(checked {', '.join(distance_priority)})",
                file=sys.stderr,
            )

    return pix_map


def conda_xre_path(*parts):
    """Build a path under $CONDA_PREFIX's torch_xmlir/xre directory.

    Returns None if CONDA_PREFIX is not set.
    """
    conda_prefix = os.environ.get('CONDA_PREFIX')
    if not conda_prefix:
        return None
    pyver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return os.path.join(
        conda_prefix, 'lib', pyver, 'site-packages',
        'torch_xmlir', 'xre', *parts
    )


def parse_c2c_map(count):
    """Parse dev to OAM mapping via C2C ID for dev indices 0..count-1."""
    mapping = {}
    mcu_util_paths = []
    mcu_util_path = conda_xre_path('tools', 'mcu_util_refactor')
    if mcu_util_path:
        mcu_util_paths.append(mcu_util_path)
    mcu_util_paths.append('/usr/local/xpu/tools/mcu_util_refactor')

    for dev_idx in range(count):
        out = None
        last_error = None
        for mcu_util_path in mcu_util_paths:
            cmd = [mcu_util_path, str(dev_idx), 'board_info']
            try:
                out = subprocess.check_output(cmd, universal_newlines=True)
                break
            except (subprocess.CalledProcessError, FileNotFoundError) as e:
                last_error = e
        if out is None:
            print(f"Error running mcu_util_refactor for dev{dev_idx}: {last_error}", file=sys.stderr)
            sys.exit(1)

        match = C2C_ID_RE.search(out)
        if match:
            oam_id = match.group(1)
            mapping[f'dev{dev_idx}'] = f'OAM{oam_id}'
    return mapping


def build_oam_to_cuda(oam_labels):
    """Build a mapping from OAM label to cuda device string.

    OAM ids may be non-contiguous (e.g. OAM4, OAM5, OAM8, OAM9); they are
    sorted by numeric id and assigned to cuda:0, cuda:1, ... in order.
    """
    def oam_key(label):
        try:
            return int(label.replace('OAM', ''))
        except ValueError:
            return float('inf')

    sorted_labels = sorted(oam_labels, key=oam_key)
    return {label: f'cuda:{idx}' for idx, label in enumerate(sorted_labels)}


def format_oam(oam_label, oam_to_cuda):
    """Convert 'OAMx' to the cuda device assigned in oam_to_cuda."""
    return oam_to_cuda.get(oam_label, oam_label)


def select_cpu_nic(nic_list):
    """Prompt user to select a CPU NIC from the list."""
    print("\nAvailable NICs:")
    for idx, nic in enumerate(nic_list):
        print(f" [{idx}] {nic}")
    while True:
        choice = input("Select the CPU NIC by number: ").strip()
        if not choice.isdigit():
            print("Please enter a valid number.")
            continue
        idx = int(choice)
        if 0 <= idx < len(nic_list):
            return nic_list[idx]
        print(f"Number out of range (0–{len(nic_list)-1}).")


def get_numa_count():
    """Determine number of NUMA nodes via lscpu."""
    try:
        out = subprocess.check_output(['lscpu'], universal_newlines=True)
    except subprocess.CalledProcessError as e:
        print(f"Error running lscpu: {e}", file=sys.stderr)
        sys.exit(1)
    for line in out.splitlines():
        if 'NUMA node(s):' in line:
            return int(line.split(':')[1].strip())
    return 1


def collect_topology():
    """Run checks, fetch topology, and parse legend, pix_map, c2c_map."""
    bad_nics = check_ib_devices_up()
    xpu_smi_paths = []
    xpu_smi_path = conda_xre_path('bin', 'xpu-smi')
    if xpu_smi_path:
        xpu_smi_paths.append(xpu_smi_path)
    xpu_smi_paths.append('xpu-smi')

    topo_out = None
    last_error = None
    for xpu_smi in xpu_smi_paths:
        try:
            topo_out = subprocess.check_output(
                [xpu_smi, 'topo', '-mo'], universal_newlines=True
            )
            break
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            last_error = e
    if topo_out is None:
        print(f"Error running xpu-smi: {last_error}", file=sys.stderr)
        sys.exit(1)
    raw_lines = topo_out.splitlines()
    lines = [strip_ansi(l) for l in raw_lines]
    # Parse components
    legend_map = parse_legend(lines)
    pix_map = parse_pix_connections(lines)
    if bad_nics:
        legend_map = {
            nic_label: nic_name
            for nic_label, nic_name in legend_map.items()
            if nic_name not in bad_nics
        }
        pix_map = {
            oam: [nic for nic in nics if legend_map.get(nic)]
            for oam, nics in pix_map.items()
        }
        pix_map = {oam: nics for oam, nics in pix_map.items() if nics}
    c2c_map = parse_c2c_map(len(pix_map))
    return legend_map, pix_map, c2c_map


def assign_nics(legend_map, pix_map, cpu_nic, oam_to_cuda):
    """Assign NIC priorities for cpu and cuda devices."""
    assigned = {}
    # CPU assignments
    numa_count = get_numa_count()
    for i in range(numa_count):
        assigned[f'cpu:{i}'] = cpu_nic
    # XPU assignments
    nic_counts = {nic: 0 for nic in legend_map.values()}
    for oam in sorted(pix_map.keys(), key=lambda x: int(x.replace('OAM',''))):
        dev = format_oam(oam, oam_to_cuda)
        candidates = [legend_map.get(n, n) for n in pix_map[oam]]
        chosen = sorted(candidates, key=lambda n: (nic_counts[n], n))[0]
        nic_counts[chosen] += 1
        assigned[dev] = chosen
    return assigned


def write_config(assigned, filename):
    """Write the assigned dict to JSON config file."""
    config = {dev: [[nic], []] for dev, nic in assigned.items()}
    try:
        with open(filename, 'w') as f:
            json.dump(config, f, indent=4)
        print(f"Configuration written to {filename}")
    except IOError as e:
        print(f"Error writing config file: {e}", file=sys.stderr)
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="Detect topology and assign NICs to devices"
    )
    parser.add_argument(
        '-o', '--output', default='nic_priority_matrix.json',
        help='Output JSON config filename (default: %(default)s)'
    )
    parser.add_argument(
        '--cpu-nic', metavar='NIC_NAME',
        help='Directly specify CPU NIC name to use, skip prompt'
    )
    args = parser.parse_args()

    # Collect topology data
    legend_map, pix_map, c2c_map = collect_topology()

    # Build OAM -> cuda mapping (handles non-contiguous OAM ids)
    oam_to_cuda = build_oam_to_cuda(pix_map.keys())

    # Display PIX connections
    print("CUDA devices through PIX to NICs:")
    for oam in sorted(pix_map.keys(), key=lambda x: int(x.replace('OAM',''))):
        cuda_dev = format_oam(oam, oam_to_cuda)
        nics = [legend_map.get(n, n) for n in pix_map[oam]]
        print(f"{cuda_dev} -> {', '.join(nics)}")

    # Display device to OAM mapping
    print("\nPCIe id to OAM id mapping:")
    for dev, oam in c2c_map.items():
        print(f"{dev} -> {oam}")

    # Determine CPU NIC
    if args.cpu_nic:
        cpu_nic = args.cpu_nic
    else:
        cpu_nic = select_cpu_nic(list(legend_map.values()))

    # Assign NICs
    assigned = assign_nics(legend_map, pix_map, cpu_nic, oam_to_cuda)

    # Final mapping
    print("\nFinal device to NIC mapping:")
    for dev, nic in assigned.items():
        print(f"{dev} -> {nic}")

    # Write config file
    write_config(assigned, args.output)

if __name__ == '__main__':
    main()

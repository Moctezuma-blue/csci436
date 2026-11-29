import argparse
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

IMAGE_DIR = Path(os.environ.get("IAAS_IMAGE_DIR", "/var/lib/libvirt/images"))
BASE_IMAGE_NAME = "noble-server-cloudimg-amd64.img"
BASE_IMAGE_URL = (
    "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
)
LIBVIRT_URI = "qemu:///system"
NAME_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,30}")

STATE_NAMES = {
    1: "running",
    2: "blocked",
    3: "paused",
    4: "shutting_down",
    5: "shut_off",
    6: "crashed",
    7: "suspended",
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    if sys.platform != "linux":
        sys.exit("iaas.py runs on Linux using KVM")
    if os.geteuid() != 0:
        sys.exit("Run as root")
    args.func(args)


def build_parser():
    parser = argparse.ArgumentParser(add_help=False)
    lineRunner = parser.add_subparsers(dest="command", required=True)

    create = lineRunner.add_parser("create", add_help=False)
    create.add_argument("name")
    create.add_argument("--ssh-key", required=True)
    create.add_argument("--memory", type=int, default=2048)
    create.add_argument("--vcpus", type=int, default=1)
    create.add_argument("--disk", type=int, default=10)
    create.set_defaults(func=create_vm)

    list_cmd = lineRunner.add_parser("list", add_help=False)
    list_cmd.set_defaults(func=list_vms)

    address = lineRunner.add_parser("address", add_help=False)
    address.add_argument("name")
    address.set_defaults(func=print_address)

    start = lineRunner.add_parser("start", add_help=False)
    start.add_argument("name")
    start.set_defaults(func=start_vm)

    stop = lineRunner.add_parser("stop", add_help=False)
    stop.add_argument("name")
    stop.add_argument("--force", action="store_true")
    stop.set_defaults(func=stop_vm)

    delete = lineRunner.add_parser("delete", add_help=False)
    delete.add_argument("name")
    delete.set_defaults(func=delete_vm)

    copy = lineRunner.add_parser("copy", add_help=False)
    copy.add_argument("name")
    copy.add_argument("file")
    copy.set_defaults(func=copy_to_vm)

    run_cmd = lineRunner.add_parser("run", add_help=False)
    run_cmd.add_argument("name")
    run_cmd.add_argument("command", nargs=argparse.REMAINDER)
    run_cmd.set_defaults(func=run_on_vm)

    return parser


def create_vm(args):
    name = validate_name(args.name)
    if args.memory < 512:
        sys.exit("memory must be at least 512MB")
    if args.vcpus < 1:
        sys.exit("vCPUs must be at least 1, You inputed less")
    if args.disk < 8:
        sys.exit("disk size must be at least 8GB")

    public_key = read_public_key(args.ssh_key)
    base_image = IMAGE_DIR / BASE_IMAGE_NAME
    if not base_image.is_file():
        sys.exit(f"base image is missing at {base_image}. You need to run setup-host.sh on this host.")

    disk = IMAGE_DIR / f"{name}.qcow2"
    if disk.exists():
        sys.exit(f"{disk} already exists")

    connection = connect()
    if domain_or_none(connection, name) is not None:
        sys.exit(f"guest {name} already exists")
    ensure_default_network(connection)

    print(f"copying {base_image.name} to {disk.name}")
    user_data_path = IMAGE_DIR / f".{name}-user-data"
    try:
        shutil.copyfile(base_image, disk)
        grow_disk(disk, args.disk)
        user_data_path.write_text(user_data(name, public_key))
        run(
            [
                "virt-install",
                "--name",
                name,
                "--memory",
                str(args.memory),
                "--vcpus",
                str(args.vcpus),
                "--disk",
                f"path={disk},format=qcow2,bus=virtio",
                "--import",
                "--osinfo",
                "ubuntu24.04",
                "--network",
                "network=default,model=virtio",
                "--graphics",
                "none",
                "--cloud-init",
                f"user-data={user_data_path}",
                "--noautoconsole",
            ]
        )
    except BaseException:
        if domain_or_none(connection, name) is None:
            disk.unlink(missing_ok=True)
        raise
    finally:
        user_data_path.unlink(missing_ok=True)

    dom = require_domain(connection, name)
    print(f"created {name}")
    print("state: running")
    address = wait_for_address(connection, dom)
    if address:
        print(f"address: {address}")
        print(f"ssh: ssh ubuntu@{address}")
        print("waiting for cloud...")
    else:
        print(f"address: not ready yet. Run: \"sudo python3 iaas.py address {name}\"")


def list_vms(args):
    connection = connect()
    domains = sorted(connection.listAllDomains(), key=lambda dom: dom.name())
    if not domains:
        print("no guests")
        return
    print(f"{'NAME':<16} {'STATE':<14} ADDRESS")
    for dom in domains:
        address = ip_for_domain(connection, dom) or "-"
        print(f"{dom.name():<16} {state_name(dom):<14} {address}")


def print_address(args):
    connection = connect()
    dom = require_domain(connection, validate_name(args.name))
    address = ip_for_domain(connection, dom)
    if not address:
        sys.exit(f"{dom.name()} has no DHCP lease yet")
    print(address)


def start_vm(args):
    connection = connect()
    dom = require_domain(connection, validate_name(args.name))
    if dom.isActive():
        print(f"{dom.name()} is already running")
        return
    ensure_default_network(connection)
    dom.create()
    print(f"started {dom.name()}")


def stop_vm(args):
    connection = connect()
    dom = require_domain(connection, validate_name(args.name))
    if not dom.isActive():
        print(f"{dom.name()} is shut off already")
        return
    if args.force:
        dom.destroy()
        print(f"stopping {dom.name()}...")
        return
    dom.shutdown()
    print(f"shutdown for {dom.name()}")


def copy_to_vm(args):
    source = Path(args.file)
    if not source.is_file():
        sys.exit(f"no file {source}")
    connection = connect()
    address = guest_address(connection, args.name)
    subprocess.run(scp_command(address, source), check=True)
    print(f"copied {source.name} to {args.name}")


def run_on_vm(args):
    command = list(args.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        sys.exit("error! no command to run")
    connection = connect()
    address = guest_address(connection, args.name)
    completed = subprocess.run(ssh_command(address, command))
    raise SystemExit(completed.returncode)


def delete_vm(args):
    connection = connect()
    name = validate_name(args.name)
    dom = require_domain(connection, name)
    files = domain_disk_files(dom)
    if dom.isActive():
        dom.destroy()
    undefine(dom)
    base_image = (IMAGE_DIR / BASE_IMAGE_NAME).resolve()
    for path in files:
        resolved = path.resolve()
        if resolved == base_image or not resolved.is_file():
            continue
        resolved.unlink()
    print(f"deleted {name}")


def connect():
    import libvirt

    connection = libvirt.open(LIBVIRT_URI)
    if connection is None:
        sys.exit(f"can't connect to libvirt via {LIBVIRT_URI}")
    return connection


def ensure_default_network(connection):
    try:
        network = connection.networkLookupByName("default")
    except Exception as exc:
        sys.exit(f"libvirt network is missing)")
    if not network.isActive():
        network.create()


def domain_or_none(connection, name):
    try:
        return connection.lookupByName(name)
    except Exception:
        return None


def guest_address(connection, name):
    dom = require_domain(connection, validate_name(name))
    if not dom.isActive():
        sys.exit(f"{name} is shut down")
    address = ip_for_domain(connection, dom)
    if not address:
        sys.exit(f"{name} has no address")
    return address


def login_key():
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        home = Path(pwd.getpwnam(user).pw_dir)
        return user, home / ".ssh" / "id_ed25519"
    return None, Path.home() / ".ssh" / "id_ed25519"


def ssh_options(key):
    if not key.is_file():
        sys.exit(f"SSH private key missing {key}")
    return ["-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new"]


def ssh_command(address, remote_command):
    user, key = login_key()
    command = ["ssh", *ssh_options(key), f"ubuntu@{address}", *remote_command]
    if user:
        return ["sudo", "-u", user, *command]
    return command


def scp_command(address, source):
    user, key = login_key()
    command = [
        "scp",
        *ssh_options(key),
        str(source),
        f"ubuntu@{address}:~/{source.name}",
    ]
    if user:
        return ["sudo", "-u", user, *command]
    return command


def require_domain(connection, name):
    dom = domain_or_none(connection, name)
    if dom is None:
        sys.exit(f"no guest named {name}")
    return dom


def undefine(dom):
    import libvirt

    flags = getattr(libvirt, "VIR_DOMAIN_UNDEFINE_NVRAM", 0)
    try:
        dom.undefineFlags(flags)
    except libvirt.libvirtError:
        dom.undefine()


def validate_name(name):
    if NAME_PATTERN.fullmatch(name) is None:
        sys.exit("Name must be a short lowercase hostname!")
    return name


def read_public_key(path):
    try:
        lines = Path(path).read_text().splitlines()
    except OSError as exc:
        sys.exit(f"cannot read SSH public key {path}: {exc}")
    key = next((line.strip() for line in lines if line.strip()), "")
    if not key or key.startswith("-----BEGIN") or len(key) > 4096:
        sys.exit(f"{path} is not SSH public key!")
    return key


def user_data(name, public_key):
    quoted_key = public_key.replace("'", "''")
    return (
        "#cloud-config\n"
        f"hostname: {name}\n"
        "preserve_hostname: false\n"
        "ssh_authorized_keys:\n"
        f"  - '{quoted_key}'\n"
    )


def grow_disk(disk, disk_gb):
    info = json.loads(run_capture(["qemu-img", "info", "--output=json", str(disk)]))
    requested = disk_gb * (1024 ** 3)
    virtual = info["virtual-size"]
    if requested < virtual:
        sys.exit(f"disk must be at least {virtual / (1024 ** 3):.0f} GB which is the size of cloud image")
    if requested - virtual < 1024 ** 2:
        return
    run(["qemu-img", "resize", str(disk), f"{disk_gb}G"])


def wait_for_address(connection, dom, timeout=45):
    deadline = time.time() + timeout
    while time.time() < deadline:
        address = ip_for_domain(connection, dom)
        if address:
            return address
        time.sleep(2)
    return None


def ip_for_domain(connection, dom):
    mac = mac_address(dom)
    if mac is None:
        return None
    try:
        network = connection.networkLookupByName("default")
        leases = network.DHCPLeases()
    except Exception:
        return None
    for lease in leases:
        if lease.get("mac", "").lower() == mac.lower() and lease.get("ipaddr"):
            return lease["ipaddr"]
    return None


def mac_address(dom):
    root = ET.fromstring(dom.XMLDesc())
    mac = root.find("./devices/interface/mac")
    if mac is None:
        return None
    return mac.get("address")


def domain_disk_files(dom):
    root = ET.fromstring(dom.XMLDesc())
    files = []
    for disk in root.findall("./devices/disk"):
        source = disk.find("source")
        if source is not None and source.get("file"):
            files.append(Path(source.get("file")))
    return files


def state_name(dom):
    state, _ = dom.state()
    return STATE_NAMES.get(state, "unknown")


def run(cmd):
    try:
        subprocess.run(cmd, check=True)
    except FileNotFoundError:
        sys.exit(f"missing command: {cmd[0]}")
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)


def run_capture(cmd):
    try:
        return subprocess.check_output(cmd, text=True)
    except FileNotFoundError:
        sys.exit(f"missing command: {cmd[0]}")
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)


if __name__ == "__main__": #Does not work without it since other files import this file
    main()

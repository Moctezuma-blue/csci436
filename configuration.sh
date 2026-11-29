#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "configure.sh should be run on the Linux KVM host!" >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root!" >&2
  exit 1
fi

modprobe kvm 2>/dev/null || true
modprobe kvm_intel 2>/dev/null || modprobe kvm_amd 2>/dev/null || true
if [[ ! -e /dev/kvm ]]; then
  echo "/dev/kvm is missing. You cannot run KVM!" >&2
  exit 1
fi

os_id=""
os_like=""
if [[ -f /etc/os-release ]]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  os_id="${ID:-}"
  os_like="${ID_LIKE:-}"
fi
family="${os_id} ${os_like}"

install_packages() {
  case "${family}" in
    *debian*|*ubuntu*)
      export DEBIAN_FRONTEND=noninteractive
      apt-get update
      apt-get install -y \
        qemu-kvm \
        libvirt-daemon-system \
        libvirt-clients \
        virtinst \
        python3 \
        python3-libvirt \
        curl \
        ovmf \
        openssh-client
      ;;
    *fedora*|*rhel*|*centos*|*rocky*|*alma*)
      dnf install -y \
        qemu-kvm \
        libvirt \
        libvirt-daemon-kvm \
        virt-install \
        python3 \
        python3-libvirt \
        curl \
        edk2-ovmf \
        dnsmasq \
        openssh-clients
      ;;
    *arch*|*manjaro*)
      pacman -Sy --noconfirm --needed \
        qemu-full \
        libvirt \
        virt-install \
        dnsmasq \
        edk2-ovmf \
        python \
        libvirt-python \
        curl \
        iptables-nft \
        openssh
      ;;
    *suse*)
      zypper --non-interactive install \
        qemu-kvm \
        libvirt \
        libvirt-daemon-qemu \
        virt-install \
        python3 \
        python3-libvirt \
        curl \
        qemu-ovmf \
        dnsmasq \
        openssh
      ;;
    *alpine*)
      apk add \
        qemu-system-x86_64 \
        qemu-img \
        libvirt \
        libvirt-daemon \
        virt-install \
        python3 \
        py3-libvirt \
        curl \
        ovmf \
        dnsmasq \
        iptables \
        openssh-client
      ;;
    *)
      if command -v apt-get >/dev/null 2>&1; then
        family="debian"
        install_packages
        return
      fi
      if command -v dnf >/dev/null 2>&1; then
        family="fedora"
        install_packages
        return
      fi
      if command -v pacman >/dev/null 2>&1; then
        family="arch"
        install_packages
        return
      fi
      if command -v zypper >/dev/null 2>&1; then
        family="suse"
        install_packages
        return
      fi
      if command -v apk >/dev/null 2>&1; then
        family="alpine"
        install_packages
        return
      fi
      echo "This Linux distribution is not recognized" >&2
      exit 1
      ;;
  esac
}

install_packages

if ! command -v ssh >/dev/null 2>&1 || ! command -v scp >/dev/null 2>&1; then
  echo "the SSH client is still missing?" >&2
  exit 1
fi

if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  systemctl enable --now libvirtd
elif command -v rc-service >/dev/null 2>&1; then
  rc-update add libvirtd default
  rc-service libvirtd start
else
  echo "Start libvirtd then run configure.sh again." >&2
  exit 1
fi

if ! virsh net-info default >/dev/null 2>&1; then
  if [[ ! -f /usr/share/libvirt/networks/default.xml ]]; then
    echo "libvirt network 'default' is missing." >&2
    exit 1
  fi
  virsh net-define /usr/share/libvirt/networks/default.xml
fi
virsh net-autostart default
virsh net-start default >/dev/null 2>&1 || true

image_dir="${IAAS_IMAGE_DIR:-/var/lib/libvirt/images}"
base_image="${image_dir}/noble-server-cloudimg-amd64.img"
base_url="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"

mkdir -p "${image_dir}"
if [[ ! -f "${base_image}" ]]; then
  echo "downloading Ubuntu 24.04 cloud image..."
  curl -fL --retry 3 -o "${base_image}.partial" "${base_url}"
  mv "${base_image}.partial" "${base_image}"
fi

key_owner="${SUDO_USER:-root}"
if [[ "${key_owner}" == "root" ]]; then
  key_home="/root"
else
  key_home="$(getent passwd "${key_owner}" | cut -d: -f6)"
fi
key_file="${key_home}/.ssh/id_ed25519"
install -d -o "${key_owner}" -g "${key_owner}" -m 700 "${key_home}/.ssh"
if [[ ! -f "${key_file}" ]]; then
  sudo -u "${key_owner}" ssh-keygen -t ed25519 -f "${key_file}" -N ""
fi

echo "host is configured. No guest has been booted"
echo "public key is ${key_file}.pub"
echo "deploy -> \"sudo bash deploy.sh\""

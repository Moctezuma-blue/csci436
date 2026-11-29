#!/bin/bash
# Boot vm1 on a configured host and check that SSH can reach it.
# Run from your normal account: sudo bash deploy.sh
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
name="${1:-vm1}"

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "deploy.sh should run on the Linux KVM host!" >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root!" >&2
  exit 1
fi

user="${SUDO_USER:-}"
if [[ -z "${user}" || "${user}" == "root" ]]; then
  echo "don't run as root!" >&2
  exit 1
fi

bash "${here}/configure.sh"

home="$(getent passwd "${user}" | cut -d: -f6)"
key="${home}/.ssh/id_ed25519"
if [[ ! -f "${key}.pub" ]]; then
  echo "SSH public key missing: ${key}.pub" >&2
  exit 1
fi

if virsh dominfo "${name}" >/dev/null 2>&1; then
  if [[ "$(virsh domstate "${name}")" != "running" ]]; then
    python3 "${here}/iaas.py" start "${name}"
  fi
else
  python3 "${here}/iaas.py" create "${name}" --ssh-key "${key}.pub"
fi

address=""
for _ in $(seq 1 30); do
  if address="$(python3 "${here}/iaas.py" address "${name}" 2>/dev/null)"; then
    break
  fi
  address=""
  sleep 2
done

if [[ -z "${address}" ]]; then
  echo "${name} has no address yet. Try: sudo python3 iaas.py address ${name}" >&2
  exit 1
fi

ssh_cmd=(ssh -i "${key}" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5)
ready=0
for _ in $(seq 1 30); do
  if sudo -u "${user}" "${ssh_cmd[@]}" "ubuntu@${address}" true; then
    ready=1
    break
  fi
  sleep 2
done

if [[ "${ready}" -ne 1 ]]; then
  echo "guest ${name} is up at ${address}, and SSH is not ready yet." >&2
  echo "try: ssh -i ${key} ubuntu@${address}" >&2
  exit 1
fi

echo "deployed ${name} at ${address}"
echo "ssh: ssh -i ${key} ubuntu@${address}"
echo "run sudo python3 iaas.py copy ${name} monte_carlo_pi.py && sudo python3 iaas.py run ${name} python3 monte_carlo_pi.py 20"

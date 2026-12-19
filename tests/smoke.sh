#!/bin/bash
# Start the real stack from a throwaway copy, with a stand-in for Rocky.
# Needs Docker, curl, and port 80 free.
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=provision-smoke MSYS_NO_PATHCONV=1
copy=$(mktemp -d)
finish() {
  (cd "$copy" && docker compose down --volumes > /dev/null 2>&1) || true
  echo "Left for inspection: $copy"
}
trap finish EXIT
git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf - | tar -xf - -C "$copy"
cd "$copy"

fail() { echo "FAIL: $*"; exit 1; }
set_env() {
  cat > .env <<ENV
SERVER_IP=127.0.0.1
SUBNET=127.0.0.0/24
CLUSTER_VIP=127.0.0.2
WORKER_IPS=127.0.0.50-127.0.0.59
SSH_PUBLIC_KEY="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@example"
ROCKY_VERSION=$1
K8S_VERSION=$2
ENV
  mkdir -p "data/rocky/$1/images/pxeboot"
  echo kernel > "data/rocky/$1/images/pxeboot/vmlinuz"
  touch "data/rocky/$1/.complete"
}
get() { curl -fsS "http://127.0.0.1/$1"; }
post() { curl -sS -H 'Content-Type: application/json' -d "$2" "http://127.0.0.1/api/$1"; }

set_env 9 1.37.4
sed -i 's/^CLUSTER_VIP=.*/CLUSTER_VIP=10.0.0.1/' .env
if ./provision up > out 2>&1; then fail "a bad setting was accepted"; fi
grep -q CLUSTER_VIP out || fail "the bad setting was not named: $(cat out)"

set_env 9 1.37.4
./provision up
for path in menu.ipxe ks/worker.cfg ks/control-plane.cfg node/join.sh node/prepare.sh \
  node/calico.yaml node/operator-crds.yaml node/k8s-provision.service rocky/9/images/pxeboot/vmlinuz; do
  get "$path" > out || fail "$path"
done
get node/node.env | grep -q 'K8S_VERSION="1.37.4"' || fail "node.env version"
for path in state/claim .env data/state/claim; do
  code=$(curl -s -o out -w '%{http_code}' "http://127.0.0.1/$path")
  [[ $code == 404 ]] || fail "$path answered $code"
done

mac=aa:bb:cc:dd:ee:01
get "api/boot/$mac/127.0.0.55" | grep -qx 'set role worker' || fail "address did not choose the role"
get "api/boot/$mac/127.0.0.60" | grep -q role && fail "another address chose a role"
post installing "{\"id\":\"$mac\"}"
get "api/boot/$mac/127.0.0.55" | grep -q role && fail "an installed machine would be erased again"
[[ $(post claim "{\"id\":\"$mac\"}") == '{"action": "init"}' ]] || fail claim
post cluster "{\"id\":\"$mac\",\"kubeconfig\":\"kc\",\"pki\":\"pki\"}"
post join '{"role":"worker"}' | grep -q 'reset-cluster' || fail "dead cluster message"

docker run --rm -i --network host provision-tests bash -s <<'INNER' || fail "TFTP or ports"
set -eu
for f in undionly.kpxe snponly.efi; do
  curl -sS -m 20 -o /tmp/f "tftp://127.0.0.1/$f"
  [ "$(stat -c %s /tmp/f)" -gt 50000 ]
done
# 0043 and 0FAB are the DHCP and network-boot discovery ports.
! awk '{print $2}' /proc/net/udp | grep -qi ':0043$\|:0FAB$'
INNER

set_env 10 1.36.8
./provision up > out
grep -q 'K8S_VERSION is 1.36.8, but the existing cluster was made with 1.37.4' out || fail "no version warning"
get menu.ipxe | grep -q rocky/10/images || fail "menu kept the old Rocky version"
get node/node.env | grep -q 'K8S_VERSION="1.36.8"' || fail "node.env kept the old version"
docker compose exec -T join kubeadm version -o short | grep -q v1.36.8 || fail "join kept the old kubeadm"

./provision status | grep -q 'A cluster exists' || fail status
echo no | ./provision reset-cluster > /dev/null && fail "reset without confirmation"
[[ $(post claim '{"id":"aa:bb:cc:dd:ee:02"}') == '{"action": "join"}' ]] || fail "state lost without confirmation"
echo yes | ./provision reset-cluster > /dev/null
if echo 'server: https://127.0.0.9:6443' | ./provision use-cluster > out 2>&1; then fail "a dead cluster was accepted"; fi
grep -q 'Nothing was changed' out || fail "no reason for refusing a dead cluster: $(cat out)"
./provision status | grep -q 'No cluster yet' || fail "a refused cluster left something behind"
[[ $(post claim '{"id":"aa:bb:cc:dd:ee:02"}') == '{"action": "init"}' ]] || fail "reset did not clear the cluster"
echo "SMOKE OK"

#!/bin/bash
# Create the cluster or join it, as the provisioning server decides.
# Exits 1 when there is nothing to do yet; systemd then tries again.
set -euo pipefail
ROOT=${ROOT:-}
# shellcheck source=/dev/null
. "$ROOT/opt/provision/node.env"
role=$(< "$ROOT/etc/provision-role")
id=$(< "$ROOT/etc/provision-id")
kube=$ROOT/etc/kubernetes
state=$ROOT/var/lib/provision
mkdir -p "$state"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# api PATH: send $work/request, leave the answer in $work/answer.
api() {
  local status
  status=$(curl -sS --max-time 60 -o "$work/answer" -w '%{http_code}' \
    -H 'Content-Type: application/json' --data-binary "@$work/request" \
    "http://$SERVER_IP/api/$1") || return 1
  [[ $status == 2* ]] && return
  echo "Provisioning server: $(jq -r '.error // empty' "$work/answer" 2> /dev/null || echo "error $status")"
  return 1
}

clean_up_unfinished() {
  if [[ -e $kube/admin.conf || -e $kube/kubelet.conf || -e $kube/pki || -e $kube/manifests/kube-vip.yaml ]]; then
    kubeadm reset -f
  fi
}

write_kube_vip() {
  local image=ghcr.io/kube-vip/kube-vip:$KUBE_VIP_VERSION interface
  interface=$(ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p;q')
  ctr image pull "$image" > /dev/null
  ctr run --rm --net-host "$image" "kube-vip-manifest-$$" /kube-vip manifest pod \
    --interface "$interface" --address "$CLUSTER_VIP" \
    --controlplane --arp --leaderElection > "$work/kube-vip.yaml"
  mkdir -p "$kube/manifests"
  # During init only super-admin.conf has any rights yet. Change just the file
  # on this machine (path:), not where the container sees it (mountPath:).
  sed "s#\bpath: /etc/kubernetes/admin.conf#path: /etc/kubernetes/$1#" "$work/kube-vip.yaml" > "$kube/manifests/kube-vip.yaml"
}

create_cluster() {
  clean_up_unfinished
  cat > "$ROOT/opt/provision/kubeadm.yaml" <<CONF
apiVersion: kubeadm.k8s.io/v1beta4
kind: ClusterConfiguration
kubernetesVersion: v$K8S_VERSION
controlPlaneEndpoint: $CLUSTER_VIP:6443
networking:
  podSubnet: $POD_CIDR
  serviceSubnet: $SERVICE_CIDR
---
apiVersion: kubeproxy.config.k8s.io/v1alpha1
kind: KubeProxyConfiguration
mode: nftables
CONF
  write_kube_vip super-admin.conf
  if ! kubeadm init --config "$ROOT/opt/provision/kubeadm.yaml"; then
    kubeadm reset -f
    return 1
  fi
  sed -i 's#/etc/kubernetes/super-admin.conf#/etc/kubernetes/admin.conf#' "$kube/manifests/kube-vip.yaml"
  touch "$state/initialized"
}

install_networking_and_publish() {
  export KUBECONFIG=$kube/admin.conf
  local tries=0 files=$ROOT/opt/provision
  # kube-vip restarts after init, so the shared address goes away briefly.
  until kubectl get --raw /readyz > /dev/null; do
    ((++tries < 30)) || return 1
    sleep 5
  done
  kubectl apply --server-side --force-conflicts -f "$files/operator-crds.yaml"
  kubectl wait --for=condition=Established --timeout=60s crd/installations.operator.tigera.io
  kubectl apply --server-side --force-conflicts -f "$files/tigera-operator.yaml"
  kubectl apply --server-side --force-conflicts -f "$files/calico.yaml"

  tar -C "$kube/pki" -czf - ca.crt ca.key sa.key sa.pub front-proxy-ca.crt front-proxy-ca.key \
    etcd/ca.crt etcd/ca.key | base64 -w0 > "$work/pki"
  jq -n --arg id "$id" --rawfile kubeconfig "$kube/admin.conf" --rawfile pki "$work/pki" \
    '{id: $id, kubeconfig: $kubeconfig, pki: $pki}' > "$work/request"
  api cluster
}

join_cluster() {
  jq -n --arg role "$role" '{role: $role}' > "$work/request"
  api join
  local command extra=()
  command=$(jq -r .command "$work/answer")
  if [[ ! $command =~ ^kubeadm\ join\ [0-9.:]+\ --token\ [a-z0-9.]+\ --discovery-token-ca-cert-hash\ sha256:[0-9a-f]+$ ]]; then
    echo "The provisioning server sent an unexpected join command."
    return 1
  fi
  clean_up_unfinished
  if [[ $role == control-plane ]]; then
    mkdir -p "$kube/pki"
    jq -r .pki "$work/answer" | base64 -d | tar -xzf - -C "$kube/pki"
    extra=(--control-plane)
  fi
  read -ra command_words <<< "$command"
  if ! "${command_words[@]}" "${extra[@]}"; then
    kubeadm reset -f
    return 1
  fi
  if [[ $role == control-plane ]]; then
    write_kube_vip admin.conf
  fi
}

if [[ $role == worker ]]; then
  join_cluster
elif [[ -e $state/initialized ]]; then
  install_networking_and_publish
else
  jq -n --arg id "$id" '{id: $id}' > "$work/request"
  api claim
  case $(jq -r .action "$work/answer") in
    init)
      create_cluster
      install_networking_and_publish
      ;;
    join) join_cluster ;;
    *)
      echo "Another control plane is creating the cluster. Waiting for it."
      exit 1
      ;;
  esac
fi

if [[ $role == control-plane ]]; then
  mkdir -p "$ROOT/home/$NODE_USER/.kube"
  cp "$kube/admin.conf" "$ROOT/home/$NODE_USER/.kube/config"
  chmod 600 "$ROOT/home/$NODE_USER/.kube/config"
  chown -R "$NODE_USER:" "$ROOT/home/$NODE_USER/.kube"
fi
touch "$state/done"
echo "This machine is now a Kubernetes $role."

FROM python:3.13-slim
ARG K8S_VERSION
ADD https://dl.k8s.io/release/v${K8S_VERSION}/bin/linux/amd64/kubeadm /usr/local/bin/kubeadm
ADD https://dl.k8s.io/release/v${K8S_VERSION}/bin/linux/amd64/kubeadm.sha256 /tmp/kubeadm.sha256
RUN echo "$(cat /tmp/kubeadm.sha256)  /usr/local/bin/kubeadm" | sha256sum --check \
 && chmod 0755 /usr/local/bin/kubeadm
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY render.py join.py ./
CMD ["python", "join.py"]

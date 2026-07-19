# Code-Brain inner worker image

Build the worker locally before choosing the Docker or Podman backend:

```bash
code-brain worker-build --runtime docker --image code-brain-worker:0.1.0
```

The runtime adds a read-only root filesystem, drops every Linux capability,
enables `no-new-privileges`, limits CPU/memory/PIDs/output/time, and mounts only
the selected Code-Brain workspace as writable. Network is disabled for analysis
jobs and enabled only for the typed HTTPS clone operation. The image is a
compatibility baseline; release automation will pin its base image digest.

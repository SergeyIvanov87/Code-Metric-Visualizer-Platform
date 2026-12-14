---
name: dood-image-packaging
description: Use when building or troubleshooting a Docker-out-of-Docker controller image that bundles several service images and starts them on a host Docker daemon.
---

# Package a Docker-out-of-Docker stack

1. **Define two Compose configurations.** The outer configuration starts the controller and connects it to Docker. The internal configuration declares the application containers, dependencies, health checks, ports, and volumes. The host daemon starts the application containers alongside the controller.
2. **Build the bundle.** Build or pull every image referenced by the internal stack with the tags it expects. Use `docker save` to write the images to an archive. Copy that archive, the internal Compose configuration, and the startup script into a controller image with the Docker CLI and Compose. Record any build variant the controller needs at runtime, such as a hardware backend.
3. **Connect to the host daemon.** Prefer a private socket proxy that allows the API operations required to load images and manage the stack. For direct mode, bind-mount the host socket and point the controller's `DOCKER_HOST` at the mounted path. Direct access grants the daemon's Docker API permissions even with a read-only bind mount. Accept the host socket as an absolute filesystem path, including for rootless Docker.
4. **Manage the lifecycle.** Wait for the daemon, run `docker load`, and start the internal stack through Compose. Publish readiness after the required services are ready. Stop the application containers and keep their persistent volumes when the controller shuts down. Put generated runtime files in writable storage and allow execution where services run generated scripts directly.
5. **Verify the packaged image.** Validate the Compose configurations, load the built controller in a clean Docker environment, and run a real application operation through its normal entry point. Check container and proxy logs when startup fails. Report which modes and build variants were exercised.

See the [PA_RAG ADR](../../../Architecture_Design_Decisions/Agentic-RAG/ADR-PA-RAG-DooD.md) for a working example.

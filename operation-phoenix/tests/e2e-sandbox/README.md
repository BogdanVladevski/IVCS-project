# End-to-end test harness

Used to test the responder against a **real Docker Engine** in an isolated
sandbox with no access to Docker Hub. Because the `nginx`, `postgres` and
`redis` images could not be pulled there:

* `phoenix-api` ran the **real** `app/api/app.py` (without a database URL);
* `phoenix-responder` ran the **real** responder code in a container, talking
  to the Docker socket, probing services over Docker DNS;
* `web` and `db` were small Python stand-ins (`standins/`): the web stand-in
  validates its config at start-up like `nginx -t`, the db stand-in listens on 5432.

Topology (container names, `phoenix-frontend` + internal `phoenix-backend`
networks, memory limits, read-only root FS, dropped capabilities) mirrors
`docker-compose.yml`. Run order: `./up.sh` then `python3 scenarios.py`.

Results: `results/results.json` (10/10 scenarios recovered automatically) and
one post-incident report per scenario in `results/incident-reports/`.
In the full stack (inside the VM) run `./chaos/chaos.sh all` and `./scripts/verify.sh`.

> **Superseded numbers.** The timings in `results/` come from this sandbox: a faster
> test config (`phoenix-test.yml`: watchdog every 2 s, verify every 1 s) and stand-ins
> for NGINX and Postgres. The numbers measured with the real images and the shipped
> `responder/phoenix.yml` are in [`docs/RESULTS.md`](../../docs/RESULTS.md); use those
> in the presentation. This folder is kept as the record of the first end-to-end test.
> `up.sh` now builds its own images, and it refuses to run while the full stack is up
> (same container names and port).

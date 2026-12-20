# gpu-demo

Two Deployments, `a` and `b`, that each ask for the app's one GPU and print the card they got (`nvidia-smi -L`), then sleep.

**Demonstrates:**

- **A GPU by its memory.** `app.yaml` asks for `gpu: {memory: 16G}`: a card of at least 16×10⁹ bytes, the size it is sold as. Render makes the claim template `env-gpu` at that floor, or at the env grant's floor where the grant names one.
- **A chart's own GPU ask, unchanged.** Each container asks for `nvidia.com/gpu: 1`, as GPU charts do; core turns that into its claim.
- **The env's quota.** The grant `gpu` holds one claim, so one Deployment's pod gets the card and the other's waits.
- **Restricted pods.** Non-root, all capabilities dropped, `RuntimeDefault` seccomp, read-only root filesystem, `priorityClassName: hosted-app`, memory request equal to limit, `strategy: Recreate`.

**Env grants needed:** `gpu`, and a node whose GPU has at least 16 GB.

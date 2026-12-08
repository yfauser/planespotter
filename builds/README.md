# Planespotter's image builds

The lab builds Planespotter's images itself, on its shared-services VKS cluster, and deploys
them through a pull request:

1. **Poll.** The CronJob `poller` reads the head of the `vcf` branch every minute. When a commit
   changes a service's directory (`api-server`, `frontend`, `adsb-sync` or `db-install`) or this
   one, it starts a PipelineRun named after the commit. GitHub cannot reach the lab, so nothing
   waits for a webhook.
2. **Build.** The Tekton Pipeline `planespotter-images` builds the four images side by side with
   BuildKit, each from its own Dockerfile in its own copy of the commit, and pushes them to the
   lab's Harbor, tagged with the commit. A run claims no volume, so it needs no storage class
   and its builds can run on different nodes.
3. **Propose.** It pins the four digests in [../ai/kustomization.yaml](../ai/kustomization.yaml)
   on a branch `build/<commit>` and opens a pull request for it.
4. **Deploy.** Merging the pull request is the deploy: Argo CD rolls the app out at those
   digests. The merge changes only that file, so it starts no build.

## What the lab provides

- Tekton, from the VKS add-on `tekton-operator`, and External Secrets, both on the cluster
- the namespace `planespotter-builds`, at the `privileged` Pod Security level, which BuildKit
  needs
- the ConfigMap `build-settings`, whose `registry` is the Harbor project to push to, and the
  ConfigMap `buildkit`, with the lab's root CA as `ca.crt` and the `buildkitd.toml` that points
  BuildKit at it
- in the Secret Store, two key-value secrets of the cluster: `<cluster>-harbor-push`, with
  `registry`, `username` and `password` for a robot account that may push to the project, and
  `<cluster>-github`, with `token`, a fine-grained token for this repository with read and write
  access to Contents and Pull requests
- the Argo CD Application that applies this directory, with the cluster, its Supervisor
  namespace and the keys patched into [secret-store.yaml](secret-store.yaml)

## Watch a build

```bash
kubectl -n planespotter-builds get pipelineruns
kubectl -n planespotter-builds logs -l tekton.dev/pipelineRun=planespotter-images-<commit> --all-containers
kubectl -n planespotter-builds logs job/<the poller's latest job>
```

# Planespotter with AI on VCF

This overlay deploys Planespotter to a VKS cluster and connects it to two VCF services instead of
running its own: a Private AI Services model endpoint answers Ask Planespotter and writes the
aircraft descriptions, and a Data Services Manager PostgreSQL holds the aircraft data. Everything
runs on processor cores, with no GPU.

| Piece | Where it runs | What it is |
|---|---|---|
| frontend, api-server, adsb-sync, Valkey | this VKS namespace, `planespotter-ai` | the app, from `../kubernetes` |
| `db-seed.yaml` | this namespace, on every sync | a Job that loads the OpenSky aircraft data into the database once |
| the database | Data Services Manager | PostgreSQL 17: a `PostgresCluster` in a Supervisor namespace |
| its password | the Secret Store | the key-value secret `planespotter-01-db`, which External Secrets reads |
| the model | Private AI Services | Qwen3 4B on the llama.cpp engine: a `ModelEndpoint` in a Supervisor namespace |

Nothing in the application is specific to VCF. The api-server knows a database host and a model
URL, so the same images run against docker-compose's Postgres and llama.cpp on a laptop.

## What it needs

- A VKS cluster. The app's pods are small; the model runs in Private AI Services, not here.
  [../clusters/planespotter](../clusters/planespotter) builds it with what it needs:
  - the Avi Kubernetes Operator, which VCF installs, as its ingress controller (`avi-lb`)
  - cert-manager, with a ClusterIssuer named `lab-ca` that issues from the lab's CA
  - External Secrets, and the vault-injector add-on VKS installs in every cluster
  - the Antrea–NSX adapter, enabled by an `AddonConfig` named `<cluster>-antrea` with
    `antreaNSX.enable: true` in the Supervisor namespace before the cluster is created
- The lab's Harbor, which holds the images [../builds](../builds) builds, and nodes that trust
  the lab's root CA, which signed Harbor's certificate. Outbound HTTPS from the cluster to
  `opensky-network.org`, and, while the model runs here, to Docker Hub's `auth.docker.io`,
  `registry-1.docker.io` and `production.cloudfront.docker.com`.
- From the cluster's pods, the database's address on port 5432 and the Private AI Services
  address on 443. With DSM's network isolation on, a database admits only its organization's
  SNAT address and DSM's own, so any other source needs an Extra Clients entry.
- In the cluster's Supervisor namespace, through VCF Automation's Cloud Consumption Interface:
  - a DSM `PostgresCluster` at version 17 with `databaseName: planespotter`:
    [../clusters/planespotter/postgres.yaml](../clusters/planespotter/postgres.yaml), which Argo
    CD applies with the cluster. Its infrastructure policy and storage policy are the platform's
    to patch in, since each build names them
  - the app user's password in the Secret Store, as the `KeyValueSecret` `planespotter-01-db`
    with the key `password`. The platform writes it, never Argo CD: the API ignores label
    selectors, so pruning would delete every key-value secret in the namespace
  - a Private AI Services `ModelEndpoint` with engine `LlamaCPP` and routing name `qwen3-4b`,
    serving the Qwen3 4B GGUF that docker-compose fetches (`ai/qwen3` at the digest in
    `docker-compose.yaml`) after `vcf pais models push` has put it in the model gallery. Give
    llama.cpp `--reasoning off` among its arguments: Qwen3 otherwise thinks aloud before every
    answer. docker-compose also passes `--ctx-size 8192 --parallel 2`.

## Build the images

The lab builds them: [../builds](../builds) watches this branch, and for each commit that changes
a service it builds the four images from their Dockerfiles, pushes them to the lab's Harbor and
opens a pull request that pins their digests in [kustomization.yaml](kustomization.yaml). Merging
the pull request is the deploy. The overlay pins each image by digest, so the cluster runs what
was built rather than whatever a tag points at when a pod starts.

## How the database reaches the app

The app signs in as its own user, `planespotter`, never as DSM's admin, and nothing about the
database is in git:

- **Address and CA.** The cluster's Supervisor namespace holds the database; the cluster cannot
  see it. On every sync of [../clusters/planespotter](../clusters/planespotter), its
  `database-setup` Job reads the database's address and CA there and writes them into this
  namespace: the `EndpointSlice` behind the Service `postgres`, and the ConfigMap
  `planespotter-db-ca`.
- **The app's user.** The same Job creates `planespotter` as DSM's admin and sets its password
  from the Secret Store, through the Supervisor's vault injector.
- **The password, here.** External Secrets reads the same key-value secret into the Secret
  `planespotter-db` ([secret-store.yaml](secret-store.yaml),
  [external-secrets.yaml](external-secrets.yaml)).

DSM's CA must carry a key usage: Python 3.13 refuses a CA certificate without one, although
`psql` accepts it, so the seed Job would load the data and the api-server would still fail to
connect. In the Supervisor namespace, `kubectl get secret pg-planespotter -o
jsonpath='{.data.ca\.crt}' | base64 -d | openssl x509 -noout -ext keyUsage` prints it.

## The model

Until Private AI Services can serve it, the model runs in this namespace: llama.cpp on CPU
([llm.yaml](llm.yaml)), the same server build and Qwen3 4B GGUF as docker-compose, on
planespotter-01's `llm-pool` node (`best-effort-large`, four cores). `LLM_BASE_URL` in
[model.env](model.env) points at it, and the first start fetches the 2.5 GB model into the
volume `llm-models`. Under the default deny ([default-deny/](default-deny/)), the app's rule
`llm-to-docker-hub` lets that fetch through, and the guardrails let the api-server, and only it,
call the model.

To move to a Private AI Services model endpoint, set `LLM_BASE_URL` in `model.env` to
`https://<Private AI Services address>/api/v1/compatibility/openai/v1` and put an API token in the
Secret `pais`, key `token`: a local account's `pais-sc-…` token, or a VCF Automation API token.
The api-server verifies the model endpoint against its own bundle of public CAs. Then take
`llm.yaml` and its generator out of [kustomization.yaml](kustomization.yaml), `llm-to-docker-hub`
out of [antrea-policy.yaml](antrea-policy.yaml), and `llm-pool` out of the cluster.

## Deploy

Argo CD applies this directory to the cluster. `SUPERVISOR_NAMESPACE` in `secret-store.yaml` and
`external-secrets.yaml` is a placeholder for the generated name of the cluster's Supervisor
namespace, which the Application patches in. The api-server and the seed Job wait for
`planespotter-db` and `planespotter-db-ca` and start once both exist. Then:

```bash
kubectl -n planespotter-ai logs job/db-seed -f    # "Import complete!" after the data load
kubectl -n planespotter-ai get pods
```

## Open it

The frontend is published at https://planespotter.workloads.lab.dreamfold.dev through Avi,
which ends TLS with a certificate from the lab's CA ([ingress.yaml](ingress.yaml)). Point that
name at the Ingress's address in the lab's DNS, and trust the lab's root CA in the browser.

Before an audience, ask one question first. The first request makes the model read its
instructions and examples, which takes several times longer than every request after it.

## Show the micro-segmentation

The connectivity page, https://planespotter.workloads.lab.dreamfold.dev/connectivity, probes every
flow from the pod it starts in and judges it against its policy: an allowed flow should
connect, a denied one should be blocked. Its first row shows how your own request arrived:
the address of the last hop before the frontend, and the `X-Forwarded-For` and
`X-Forwarded-Proto` headers the hops added.

Each flow also names the rule that decides it, as Antrea answers. Antrea applies policy at each
pod's own port on its node, so a flow between two pods meets the rules of both, whichever nodes they
run on. For such a flow the api-server asks Antrea's `NetworkPolicyEvaluation` API (Antrea 2.0)
which rule decides it, from the probing pod to a running pod behind the destination's Service, and
reads that policy's tier: an `nsx-category-*` tier is a vDefend guardrail, which the page shows in
its own column, `application` the app's rule, and `baseline` the default deny. The map above the
table draws the same flows: solid allowed, dashed denied, coloured by verdict and badged with the
deciding layer. A flow to an address or a name outside the cluster, such as the database or
OpenSky, gets no rule: Antrea names rules only between pods. The api-server asks with its own
service account, which may read Services, pods and Antrea's policies and create evaluations, and
nothing else ([api-server-rbac.yaml](api-server-rbac.yaml)); the app's rule
`api-server-to-kubernetes-api` lets it reach the Kubernetes API under the default deny. Outside
Kubernetes the page says Antrea was not asked.

The namespace's policy is in three layers, each with one owner, who writes it in their own tool.
Antrea evaluates the layers in this order, and the first rule that matches a flow decides it:

| Layer | Owner | Where it is written | Antrea tier |
|---|---|---|---|
| Guardrails | security admin | NSX, as vDefend rules that the Antrea–NSX adapter pushes into the cluster | `nsx-category-application` |
| The app's rules | developer | [antrea-policy.yaml](antrea-policy.yaml) | `application` |
| Default deny | platform engineer | [default-deny/](default-deny/) | `baseline` |

- **Guardrails** allow the flows between the app's tiers and out to the services it uses: frontend
  to api-server, api-server and adsb-sync to Valkey, api-server and `db-seed` to the database's
  address, and api-server to the model: the `llm` pod while the model runs here, a Private AI
  Services endpoint's address once the platform knows it. They also admit the load
  balancer, and only it, to the frontend and to cert-manager's HTTP-01 solver: from the data
  networks of the Avi Service Engines that serve the cluster, which the platform reads from Avi.
  They hold allow rules only. NSX's tiers come before every native one, so a deny there would
  decide flows before the app's rules were reached. They are not in this repository: the platform
  writes them through NSX's API, for this cluster's Antrea container cluster, with groups that
  select the app's pods by namespace and label and the database, the model and the load balancer
  by address.
- **The app's rules** allow DNS for every pod; adsb-sync to OpenSky and the `llm` pod to Docker
  Hub by name, which the guardrails cannot express because NSX's Antrea groups match namespaces,
  pods, services and addresses, not domain names; the api-server's status checks of adsb-sync
  and the frontend; and the api-server to the Kubernetes API, for the connectivity page's rules.
- **The default deny** drops every other flow into or out of the namespace. It is a kustomize
  component that this overlay leaves out, and it is off until the app's traffic under the
  guardrails has been watched. The platform's Argo CD Application switches it on by naming it
  (`spec.source.kustomize.components: [default-deny]`), which the platform does only when asked
  and only once the guardrails are in the cluster: applied before them, the deny would stop the
  flows they allow. Removing the component switches it off again.

A flow between two pods needs an allow on both sides, out of one pod and into the other, since the
default deny covers both directions. With the deny on, the connectivity page's denied flows, such as
the frontend to the database or the api-server to OpenSky, are dropped by it, since no layer allows
them; with it off, they connect, and the page shows them as not enforced.

Browse through the ingress address, not with `kubectl port-forward`: port-forward reaches the
pod through the Kubernetes API server and the kubelet, so its traffic never crosses the path the
policy protects.

## Upgrade

Commit a change to a service. The lab builds it and opens a pull request with the new digests;
merge it, and Argo CD rolls the app out.

## Change the model or where it runs

- **Another model.** Create another `ModelEndpoint` and set `LLM_MODEL` in `model.env` to its
  routing name. Private AI Services does not let an existing endpoint's fields change, so a new
  llama.cpp argument also means a new endpoint.
- **Another server.** Set `LLM_BASE_URL` in `model.env` to any OpenAI-compatible endpoint and give the `pais`
  Secret its token. The application does not change.

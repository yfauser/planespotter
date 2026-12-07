# Planespotter with AI on VCF

This overlay deploys Planespotter to a VKS cluster and connects it to two VCF services instead of
running its own: a Private AI Services model endpoint answers Ask Planespotter and writes the
aircraft descriptions, and a Data Services Manager PostgreSQL holds the aircraft data. Everything
runs on processor cores, with no GPU.

| Piece | Where it runs | What it is |
|---|---|---|
| frontend, api-server, adsb-sync, Valkey | this VKS namespace, `planespotter-ai` | the app, from `../kubernetes` |
| `db-seed.yaml` | this namespace, once | a Job that loads the OpenSky aircraft data into the database |
| the database | Data Services Manager | PostgreSQL 17: a `PostgresCluster` in a Supervisor namespace |
| the model | Private AI Services | Qwen3 4B on the llama.cpp engine: a `ModelEndpoint` in a Supervisor namespace |

Nothing in the application is specific to VCF. The api-server knows a database host and a model
URL, so the same images run against docker-compose's Postgres and llama.cpp on a laptop.

## What it needs

- A VKS cluster. The app's pods are small; the model runs in Private AI Services, not here.
  The cluster needs:
  - Contour, as its ingress controller
  - cert-manager with a ClusterIssuer named `lab-ca` that issues from the lab's CA
  - the Antrea–NSX adapter, enabled by an `AddonConfig` named `<cluster>-antrea` with
    `antreaNSX.enable: true` in the Supervisor namespace before the cluster is created
- Outbound HTTPS from the cluster to `ghcr.io` and `opensky-network.org`.
- From the cluster's pods, the database's address on port 5432 and the Private AI Services
  address on 443. With DSM's network isolation on, a database admits only its organization's
  SNAT address and DSM's own, so any other source needs an Extra Clients entry.
- In a Supervisor namespace, through VCF Automation's Cloud Consumption Interface:
  - a DSM `PostgresCluster` at version 17 with `databaseName: planespotter`, keeping the
    default admin user, `pgadmin`: [../clusters/planespotter/postgres.yaml](../clusters/planespotter/postgres.yaml),
    which Argo CD applies with the cluster. Its infrastructure policy and storage policy are
    the platform's to patch in, since each build names them
  - a Private AI Services `ModelEndpoint` with engine `LlamaCPP` and routing name `qwen3-4b`,
    serving the Qwen3 4B GGUF that docker-compose fetches (`ai/qwen3` at the digest in
    `docker-compose.yaml`) after `vcf pais models push` has put it in the model gallery. Give
    llama.cpp `--reasoning off` among its arguments: Qwen3 otherwise thinks aloud before every
    answer. docker-compose also passes `--ctx-size 8192 --parallel 2`.

## Build the images

Each service builds from its Dockerfile. The lab's nodes are x86, so build for `linux/amd64`:

```bash
commit=$(git rev-parse --short HEAD)
for service in api-server frontend adsb-sync db-install; do
  docker buildx build --platform linux/amd64 --push \
    -t ghcr.io/darrylcauldwell/planespotter-ai/$service:latest \
    -t ghcr.io/darrylcauldwell/planespotter-ai/$service:$commit ./$service
  docker buildx imagetools inspect ghcr.io/darrylcauldwell/planespotter-ai/$service:$commit | grep ^Digest
done
```

Put the four digests in [kustomization.yaml](kustomization.yaml): the overlay pins each image by
digest, so the cluster runs what was built and tested rather than whatever `:latest` is when a
pod starts. Make the four packages public on GitHub, and the cluster pulls them without a
registry Secret.

## Point it at the services

Two values in [services.yaml](services.yaml) exist only once the services are provisioned:

- `DATABASE_HOST`: the database's address, from the `PostgresCluster`'s status
- `LLM_BASE_URL`: `https://<Private AI Services address>/api/v1/compatibility/openai/v1`

Fill them in and commit them. The credentials stay out of git.

**From the database.** In the Supervisor namespace that holds it:

```bash
kubectl get postgrescluster planespotter -o jsonpath='{.status.connection}'   # host, port, passwordRef
kubectl get secret <passwordRef> -o jsonpath='{.data.password}' | base64 -d > db-password
kubectl get secret <passwordRef> -o jsonpath='{.data.ca\.crt}' | base64 -d > db-ca.crt
openssl x509 -in db-ca.crt -noout -ext keyUsage
```

The last line must print a key usage. Python 3.13 refuses a CA certificate without one, although
`psql` accepts it, so the seed Job would load the data and the api-server would still fail to
connect.

**From Private AI Services.** Put an API token in `pais-token`: a local account's `pais-sc-…`
token, or a VCF Automation API token. Put the CA certificate that signed the Private AI Services
address's certificate in `pais-ca.crt`; `openssl s_client -connect <address>:443 -showcerts`
shows the chain.

## Deploy

```bash
kubectl apply -k ai/
kubectl -n planespotter-ai create secret generic planespotter-db \
  --from-file=password=db-password --from-file=ca.crt=db-ca.crt
kubectl -n planespotter-ai create secret generic pais \
  --from-file=token=pais-token --from-file=ca.crt=pais-ca.crt
rm db-password pais-token
```

The api-server and the seed Job wait for their Secrets and start once both exist. Then:

```bash
kubectl -n planespotter-ai logs job/db-seed -f    # "Import complete!" after the data load
kubectl -n planespotter-ai get pods
```

## Open it

The frontend is published at https://planespotter.workloads.lab.dreamfold.dev through the
cluster's ingress controller, which ends TLS with a certificate from the lab's CA
([ingress.yaml](ingress.yaml)). Point that name at the ingress controller's LoadBalancer
address in the lab's DNS, and trust the lab's root CA in the browser.

Before an audience, ask one question first. The first request makes the model read its
instructions and examples, which takes several times longer than every request after it.

## Show the micro-segmentation

The connectivity page, https://planespotter.workloads.lab.dreamfold.dev/connectivity, probes every
flow from the pod it starts in and judges it against its policy: an allowed flow should
connect, a denied one should be blocked. Its first row shows how your own request arrived:
the address of the last hop before the frontend, and the `X-Forwarded-For` and
`X-Forwarded-Proto` headers the hops added.

The policy is in two parts:

- **The app's allow rules** are Antrea policies in [antrea-policy.yaml](antrea-policy.yaml),
  in Antrea's Application tier: DNS for every pod, and adsb-sync to OpenSky by name, which NSX
  cannot express because its Antrea groups do not match domain names.
- **Everything else** is written in NSX and pushed to the cluster through the Antrea–NSX
  adapter. Allow what the app needs: frontend to api-server, api-server and adsb-sync to Valkey,
  api-server and `db-seed` to the database's address, api-server to the model's. Then deny the
  rest of the namespace in the Baseline tier, which Antrea evaluates after the app's rules.

Browse through the ingress address, not with `kubectl port-forward`: port-forward reaches the
pod through the Kubernetes API server and the kubelet, so its traffic never crosses the path the
policy protects.

## Upgrade

Build and push again, put the new digests in `kustomization.yaml`, and apply it:

```bash
kubectl apply -k ai/
```

## Change the model or where it runs

- **Another model.** Create another `ModelEndpoint` and set `LLM_MODEL` in `services.yaml` to its
  routing name. Private AI Services does not let an existing endpoint's fields change, so a new
  llama.cpp argument also means a new endpoint.
- **Another server.** Set `LLM_BASE_URL` to any OpenAI-compatible endpoint and give the `pais`
  Secret its token and CA. The application does not change.

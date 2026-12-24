# Load test

`run.sh` sends POST requests to `add`, `sub`, `mul`, `div` and GET requests to `history` of the EKS backend
(`/api/eks/v1/...`) for a few minutes, so the HorizontalPodAutoscalers add replicas. It needs only `bash` and `curl`.

## Before you start

1. The application must be up, and the NAT gateway of `dev` on.
2. Get a Cognito **ID token** of a test user (the webpage repository documents how) and put it in a file, for example
   `~/id-token.txt` (`chmod 600`). Delete the file afterwards. The token lasts one hour; the script stops with a
   message when the API answers 401.
3. To watch the cluster you need `kubectl` access, which the platform repository provides. `./run.sh --print-watch`
   prints the commands. The script was written to run from the platform bastion; that path has not been checked since
   the platform moved to its own repository.

## Run

```
./scripts/loadtest/run.sh --url https://<api host> --token-file ~/id-token.txt --duration 300 --concurrency 20
./scripts/loadtest/run.sh --url https://<api host> < ~/id-token.txt     # token from the standard input
```

The token is never an argument (so it is not in the shell history nor in `ps`), is never printed, and is held only
in a private temporary header file removed when the script ends. At the end it prints the number of requests by
HTTP status. Mostly `200`; a few `429`, `502`, `503` or `000` while pods start are normal; many `401` or `403` mean
a bad token.

## What to record

`kubectl get hpa -n calculator -w` and `kubectl get pods -n calculator -o wide -w` show the replicas reached per
workload (in `dev` from 1 up to 2) and, after the load stops, the return to 1 (5 minute stabilization window). Node
scaling belongs to the platform. The requests of the pods are small, so no node may be added; record the result as it is.

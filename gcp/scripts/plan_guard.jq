# Stops when a saved plan deletes, replaces or forgets a protected resource; otherwise lists its changes.
# Usage: jq -nr --arg protected "google_project google_storage_bucket" -f gcp/scripts/plan_guard.jq plan.json
# Only addresses and attribute names are printed: values can hold identifiers.
input
| if (.format_version | not) or .errored == true then error("not a complete plan") else . end
| ($protected | split(" ") | map(select(. != ""))) as $types
| if $types == [] then error("no protected types given") else . end
| [.resource_changes[]? | select(.mode == "managed")] as $changes
| [$changes[]
    | select(.type as $t | $types | index([$t]))
    | select(.change.actions | any(. == "delete" or . == "forget"))
    | "\(.change.actions | join("+")) \(.address)"] as $refused
| if $refused != [] then error("protected resource: " + ($refused | join(", "))) else . end
| [$changes[]
    | select(.change.actions != ["no-op"])
    | .change as $c
    | "\($c.actions | join("+")) \(.address)"
      + (if $c.actions == ["update"]
         then " (" + ([$c.after | keys[] | select($c.before[.] != $c.after[.])] | join(", ")) + ")"
         else "" end)]
| if . == [] then "no changes" else .[] end

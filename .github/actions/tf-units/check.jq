# One line per change of a `terragrunt show -json` plan: actions, address and type, nothing else. A line starting with
# BLOCKED stops the run. A deployment may not delete, replace or forget, except the temporary entries of
# allowed-changes.txt ($allow) for this unit ($unit). A destroy ($destroy) may only delete, and never the history table
# or anything of the unit history. An import is shown ("import", never its id), also when nothing else changes.
# Never allowed at all: a change of the encryption of the history table (another key on the live table).
# Never allowed by a temporary entry: the key, the database, the history table, the secrets and the bucket.
def never: ["aws_kms_key", "aws_db_instance", "aws_dynamodb_table", "aws_secretsmanager_secret", "aws_s3_bucket"];
def entries:
  $allow | split("\n") | map(rtrimstr("\r") | select(. != "" and (startswith("#") | not)))
  | map(if test("^[a-z]+ (replace|delete|forget) [^ ].*$") then . else error("bad entry in the allow-list") end);
def kind($a):
  if ($a | index("forget")) != null then "forget"
  elif ($a | index("delete")) == null then null
  elif ($a | index("create")) != null then "replace"
  else "delete" end;

if (.format_version | type) != "string" then error("not a plan") else . end
| entries as $entries
| (.resource_changes // [])[]
| .change.actions as $a
| (.change.importing != null) as $import
| select($import or ($a != ["no-op"] and $a != ["read"]))
| kind($a) as $kind
| .type as $type
| "\($unit) \($kind) \(.address)" as $key
| ($type == "aws_dynamodb_table" and .change.before != null and .change.after != null
   and (.change.before.server_side_encryption != .change.after.server_side_encryption
        or any(.change.after_unknown.server_side_encryption | ..; . == true))) as $rekey
| (if $destroy then $a != ["delete"] or $type == "aws_dynamodb_table" or $unit == "history"
   elif $rekey then true
   elif $kind == null then false
   else (never | index([$type])) != null or ($entries | index([$key])) == null
   end) as $blocked
| (if $blocked then "BLOCKED " else "" end) + "\($a | join("+"))\(if $import then "+import" else "" end) \(.address) \(.type)"

// conn_id generation (crypto.randomUUID-based); frontend-api.md sec 2.3.
// api:83-84: use a FRESH connection id for every stream attempt; never
// reuse one -- a reused conn_id risks the 409 (one stream per conn_id).
export function newConnId(): string {
  return crypto.randomUUID();
}

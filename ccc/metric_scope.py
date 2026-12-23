"""Read scope for statistics ONLY. No scheduler, account mutation, or RPC users."""
from .workspaces import account_key, user_key

def scope(db, store, owner):
    bound=store.get("profile_user")
    if not bound:
        return "creator_account_id=?", (owner,)
    cols={r[1] for r in db.execute("pragma table_info(threads)")}
    if "creator_user_id" not in cols:
        return "0", ()
    known=set(store.workspace_plans())
    known.add(account_key(owner))
    pairs=[(a,u) for a,u in db.execute("select distinct creator_account_id,creator_user_id from threads")
           if account_key(a) in known and user_key(u)==bound]
    if not pairs:
        return "0", ()
    return ("(creator_account_id,creator_user_id) IN ("+",".join("(?,?)" for _ in pairs)+")",
            tuple(item for pair in pairs for item in pair))

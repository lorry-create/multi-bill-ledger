import { shallowRef, watch } from "vue";
import type { AssistantClientAction } from "../api/client.generated";
import { auth } from "../session";
import { syncAction } from "./contracts";

export const assistantOwner = () => auth.session ? auth.session.user.id + ":" + auth.generation : null;
type Ticket = { owner: string; action: AssistantClientAction };
export const assistantInbox = shallowRef<Ticket | null>(null);
const consumed = new Map<string, number>();
watch(assistantOwner, () => { assistantInbox.value = null; consumed.clear(); }, { flush: "sync" });

export function offerAssistantAction(value: unknown, owner: string | null): boolean {
  const now = Date.now();
  for (const [id, expires] of consumed) if (expires <= now) consumed.delete(id);
  if (!owner || owner !== assistantOwner() || !syncAction(value, now) ||
      (assistantInbox.value && syncAction(assistantInbox.value.action, now)) ||
      consumed.has(value.action_id) || consumed.size >= 64) return false;
  consumed.set(value.action_id, Date.parse(value.expires_at));
  assistantInbox.value = { owner, action: value };
  return true;
}

export function takeAssistantAction(ticket: Ticket): AssistantClientAction | null {
  if (ticket !== assistantInbox.value) return null;
  assistantInbox.value = null;
  return ticket.owner === assistantOwner() && syncAction(ticket.action) ? ticket.action : null;
}

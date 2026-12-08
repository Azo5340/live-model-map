import { ago, STATUS } from "../format";
import type { TodoItem, TodoKind } from "../types";

const KIND_COLOR: Record<TodoKind, string> = {
  security_incident: STATUS.security_incident.color,
  down: STATUS.down.color,
  degraded: STATUS.degraded.color,
  new_model: "#FFFFFF",
};

/** What needs attention right now; items leave the list once the model is back to normal. */
export default function TodoList({
  items,
  onSelect,
  empty,
}: {
  items: TodoItem[];
  onSelect: (id: string) => void;
  empty: string;
}) {
  return (
    <div className="flex flex-col">
      <ul className="space-y-1 px-2 py-3">
        {items.length === 0 && <li className="px-2 text-sm text-slate-400">{empty}</li>}
        {items.map((item) => (
          <li key={item.id}>
            <button
              className="block w-full rounded-lg px-2 py-1.5 text-left text-sm hover:bg-white/5"
              onClick={() => onSelect(item.model_id)}
            >
              <div className="flex items-center gap-1.5 text-xs">
                <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: KIND_COLOR[item.kind] }} />
                <span style={{ color: KIND_COLOR[item.kind] }}>{item.title}</span>
                <span className="ml-auto shrink-0 text-[11px] text-slate-500">{ago(item.since)}</span>
              </div>
              <div className="truncate">{item.model_name}</div>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

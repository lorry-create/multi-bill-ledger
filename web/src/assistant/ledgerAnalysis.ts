/** Separate, non-authoritative text produced from opted-in aggregate facts. */
import { object, textWithin } from "./contracts";

export type LedgerAnalysis = {
  status: "answered" | "unavailable";
  text: string | null;
  code: string | null;
};

export function checkedLedgerAnalysis(raw: unknown): LedgerAnalysis | null {
  if (!object(raw) || (raw.status !== "answered" && raw.status !== "unavailable")) return null;
  const code = typeof raw.code === "string" && /^[A-Z][A-Z0-9_]{1,79}$/.test(raw.code) ? raw.code : null;
  if (raw.status === "answered") {
    if (!textWithin(raw.text, 360) || !raw.text.trim()) return null;
    return { status: "answered", text: raw.text, code: null };
  }
  return { status: "unavailable", text: null, code };
}

export function ledgerAnalysisHint(code: string | null) {
  switch (code) {
    case "MODEL_DISABLED": return "这个部署未开启 DeepSeek，因此只显示归账结果。";
    case "MODEL_NOT_CONFIGURED": return "DeepSeek 尚未配置，已保留归账结果。";
    case "MODEL_AUTH_FAILED": return "DeepSeek 访问未通过验证，归账结果不受影响。";
    case "MODEL_RATE_LIMITED": return "DeepSeek 暂时繁忙，归账结果不受影响。";
    case "MODEL_TIMEOUT": return "DeepSeek 解读超时，归账结果不受影响。";
    case "MODEL_INVALID_RESPONSE": return "DeepSeek 的解读未通过校验，归账结果不受影响。";
    case "MODEL_NO_SAFE_LEDGER_STATS": return "这里没有可发送的汇总统计；本次仅由归账在本地处理。";
    default: return "DeepSeek 未能提供解读。上面的归账结果仍可使用。";
  }
}

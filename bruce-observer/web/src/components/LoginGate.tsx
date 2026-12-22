import { FormEvent, useState } from "react";
import { Lock, TrendingUp } from "lucide-react";
import { api, ApiError } from "../api/client";

interface LoginGateProps {
  onSuccess: () => void;
}

export function LoginGate({ onSuccess }: LoginGateProps) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password.trim()) {
      setError("请输入访问密码");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await api.login(password);
      onSuccess();
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("登录请求失败，请检查网络连接");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="login-shell">
      <form className="login-card stagger" onSubmit={handleSubmit}>
        <div className="brand-group">
          <div className="brand-mark">
            <TrendingUp size={18} />
          </div>
          <div>
            <h1 className="brand-title">A 股市场状态与数据看板</h1>
            <div className="brand-sub">个人私密访问验证</div>
          </div>
        </div>

        <p style={{ fontSize: 13.5, color: "var(--ink-muted)" }}>
          本看板部署于私有服务器，仅用于个人日常市场状态追踪与复盘。请输入预设访问密码进入。
        </p>

        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <label
            htmlFor="bruce-web-password"
            style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)" }}
          >
            访问密码
          </label>
          <input
            id="bruce-web-password"
            className="login-input"
            type="password"
            autoComplete="current-password"
            autoFocus
            placeholder="请输入访问密码"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={submitting}
          />
        </div>

        {error && <div className="error-box">{error}</div>}

        <button className="pill-btn primary" type="submit" disabled={submitting} style={{ justifyContent: "center" }}>
          <Lock size={15} />
          {submitting ? "验证中..." : "进入看板"}
        </button>

        <div style={{ fontSize: 11.5, color: "var(--ink-muted)", borderTop: "1px solid var(--hairline)", paddingTop: 12 }}>
          数据来源：同花顺金融数据 API 及公开市场统计 · 状态描述 ≠ 择时指令 · 不构成任何投资建议
        </div>
      </form>
    </div>
  );
}

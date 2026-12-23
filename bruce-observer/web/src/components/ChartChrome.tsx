import { useEffect, useRef, useState } from "react";
import { ArrowLeft, HelpCircle, TrendingUp } from "lucide-react";

interface ChartHelpTipProps {
  text: string;
}

/** 标题旁轻量 `?` 悬浮/点击说明气泡，替代常驻两行的静态“怎么看”教程。 */
export function ChartHelpTip({ text }: ChartHelpTipProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <span
      className="help-tip-wrap"
      ref={wrapRef}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="help-tip-btn"
        aria-label="查看图表口径与读法说明"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <HelpCircle size={14} />
      </button>
      {open && (
        <span className="help-tip-popover" role="tooltip">
          {text}
        </span>
      )}
    </span>
  );
}

export interface SubPageSection {
  id: string;
  label: string;
}

interface SubPageNavProps {
  sections: SubPageSection[];
  onBackOverview?: () => void;
  hs300Overlay?: boolean;
  hs300Available?: boolean;
  onToggleHs300?: () => void;
}

/** 二级图表页顶部快捷导航条：返回总览 + 页内锚点胶囊 + 一键叠加沪深 300 复盘对照。 */
export function SubPageNav({
  sections,
  onBackOverview,
  hs300Overlay,
  hs300Available = true,
  onToggleHs300,
}: SubPageNavProps) {
  const scrollToSection = (id: string) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
    el.classList.remove("anchor-flash");
    void el.offsetWidth;
    el.classList.add("anchor-flash");
    window.setTimeout(() => el.classList.remove("anchor-flash"), 1800);
  };

  return (
    <div className="subpage-nav stagger stagger-1" aria-label="页内快捷导航">
      <div className="subpage-nav-left">
        {onBackOverview && (
          <button type="button" className="subpage-back-btn" onClick={onBackOverview}>
            <ArrowLeft size={14} />
            返回今日总览
          </button>
        )}
        <div className="subpage-chips">
          {sections.map((s) => (
            <button
              key={s.id}
              type="button"
              className="subpage-chip"
              onClick={() => scrollToSection(s.id)}
            >
              {s.label}
            </button>
          ))}
        </div>
      </div>

      {onToggleHs300 && (
        <div className="subpage-nav-right">
          {hs300Overlay && !hs300Available && (
            <span className="hs300-missing-hint">
              接口暂未返回沪深 300 序列，请重启后端 Web 服务后刷新
            </span>
          )}
          <button
            type="button"
            className={`hs300-toggle-btn ${hs300Overlay ? "active" : ""}`}
            aria-pressed={Boolean(hs300Overlay)}
            onClick={onToggleHs300}
            title="在长周期走势图右侧叠加暖金色沪深 300 走势与历史关键宏观节点"
          >
            <TrendingUp size={14} />
            {hs300Overlay ? "已叠加沪深 300 复盘对照" : "叠加沪深 300 复盘对照"}
          </button>
        </div>
      )}
    </div>
  );
}

interface SectionGroupHeadProps {
  step: string;
  title: string;
  subtitle: string;
}

export function SectionGroupHead({ step, title, subtitle }: SectionGroupHeadProps) {
  return (
    <div className="section-group-head">
      <span className="section-group-step num">{step}</span>
      <h2 className="section-group-title">{title}</h2>
      <span className="section-group-sub">{subtitle}</span>
    </div>
  );
}

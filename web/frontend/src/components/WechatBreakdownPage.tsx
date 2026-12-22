import { useCallback, useEffect, useState } from 'react';
import {
  createIdea,
  fetchWechatPending,
  runWechatBreakdown,
  type WechatPendingListing,
  type WechatBreakdownResult,
} from '../lib/api';
import { renderMarkdown } from '../lib/sanitize';
import { IconFire, IconIdea, IconSkills, IconLayers } from './icons';

interface WechatBreakdownPageProps {
  persona: string;
}

type Mode = 'table' | 'paste';

/**
 * 拆解工位（分支新增页，不动原「爆款拆解」页）。
 *
 * 原版拆解页保持贴文本→对话的原形态；这一页管的是产线那段：
 * 从待拆表取料（发文满 7 天 / 同题取阅读最高 / 已拆跳过，规矩在服务端）→
 * 拆解（服务端拼情报卡、调模型）→ 报告落 outputs\拆解\日期\ → 抽选题 + 素材卡候选。
 */
export default function WechatBreakdownPage({ persona }: WechatBreakdownPageProps) {
  const [mode, setMode] = useState<Mode>('table');
  const [listing, setListing] = useState<WechatPendingListing | null>(null);
  const [listingLoading, setListingLoading] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);

  const [title, setTitle] = useState('');
  const [account, setAccount] = useState('');
  const [body, setBody] = useState('');

  const [result, setResult] = useState<WechatBreakdownResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [toast, setToast] = useState('');

  const loadListing = useCallback(async () => {
    setListingLoading(true);
    try {
      const data = await fetchWechatPending();
      setListing(data);
      const first = data.eligible?.[0]?.row ?? null;
      setSelected((prev) => (prev !== null && data.eligible?.some((i) => i.row === prev) ? prev : first));
    } catch (e) {
      setError(e instanceof Error ? e.message : '读取待拆表失败');
    } finally { setListingLoading(false); }
  }, []);

  useEffect(() => { if (mode === 'table') void loadListing(); }, [mode, loadListing]);

  const run = async () => {
    setLoading(true); setResult(null); setError('');
    try {
      const payload = mode === 'table'
        ? { row: selected ?? undefined, force: false }
        : { body: body.trim(), title: title.trim(), account: account.trim(), force: true };
      const res = await runWechatBreakdown(payload);
      setResult(res);
      if (mode === 'table') void loadListing();
    } catch (e) {
      setError(e instanceof Error ? e.message : '拆解失败，请重试');
    } finally { setLoading(false); }
  };

  const saveOne = async (pickTitle: string, point: string) => {
    try {
      await createIdea({
        title: pickTitle.slice(0, 60),
        note: `${point}\n\n来源：${result?.report || '拆解'}\n${persona ? `画像：${persona}` : ''}`.trim(),
        source: '拆解工位',
        status: 'pending',
      });
      setToast('已存入选题库');
    } catch (e) {
      setToast(e instanceof Error ? e.message : '存入失败');
    } finally { setTimeout(() => setToast(''), 2200); }
  };

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setToast('已复制');
    } catch { setToast('复制失败，请手动选中'); }
    setTimeout(() => setToast(''), 1800);
  };

  const canRun = mode === 'table' ? selected !== null : body.trim().length > 30;
  const eligible = listing?.eligible || [];

  return (
    <div className="page-scroll breakdown-page">
      <div className="page-head">
        <div>
          <h1 className="page-title"><IconLayers size={21} /> 拆解工位</h1>
          <p className="page-subtitle">
            从待拆表取一篇，或自己贴正文；拆完报告自动落盘，选题和素材卡候选一起给你。
            （纯贴文本、直接对话拆解的用法还在「爆款拆解」页）
          </p>
        </div>
      </div>

      <div className="breakdown-body">
        <div style={{ display: 'flex', gap: 8, marginBottom: 14 }}>
          <button className={`btn ${mode === 'table' ? 'btn-primary' : ''}`} onClick={() => setMode('table')}>
            <IconLayers size={14} /> 从待拆表取
          </button>
          <button className={`btn ${mode === 'paste' ? 'btn-primary' : ''}`} onClick={() => setMode('paste')}>
            <IconSkills size={14} /> 贴正文
          </button>
        </div>

        {mode === 'table' && (
          <div className="panel">
            <div className="panel-title">
              <IconLayers size={14} /> 待拆表 {listing ? `· 共 ${listing.total} 行，可拆 ${eligible.length} 篇` : ''}
              <button className="btn btn-ghost" style={{ marginLeft: 'auto', padding: '2px 8px' }}
                disabled={listingLoading} onClick={() => void loadListing()}>
                {listingLoading ? '…' : '刷新'}
              </button>
            </div>

            {listing && !listing.ok && (
              <div className="hint hint-warn" style={{ marginTop: 8 }}>
                {listing.error}
                {listing.missing_columns?.length > 0 && (
                  <div style={{ marginTop: 4, opacity: 0.8 }}>缺列：{listing.missing_columns.join('、')}</div>
                )}
              </div>
            )}

            {eligible.length === 0 && listing?.ok && (
              <div className="hint" style={{ marginTop: 8 }}>
                没有符合规矩的待拆篇（发文满 7 天、同题只取阅读最高、已拆跳过）。可以先贴正文。
              </div>
            )}

            {eligible.length > 0 && (
              <div style={{ marginTop: 8, maxHeight: 300, overflow: 'auto' }}>
                {eligible.slice(0, 30).map((it) => (
                  <label key={it.row}
                    style={{
                      display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 6px',
                      borderBottom: '1px solid rgba(0,0,0,0.06)', cursor: 'pointer',
                      background: selected === it.row ? 'rgba(0,0,0,0.03)' : 'transparent',
                    }}>
                    <input type="radio" name="wechat-pick-row" checked={selected === it.row}
                      onChange={() => setSelected(it.row)} style={{ marginTop: 3 }} />
                    <span style={{ flex: 1 }}>
                      <span style={{ display: 'block' }}>{it.title}</span>
                      <span style={{ display: 'block', fontSize: 12, opacity: 0.65, marginTop: 2 }}>
                        {it.account} · 阅读 {it.reads} · 倍数 {it.mult || '—'}
                        {it.viral ? ` · ${it.viral}` : ''} · 行 {it.row}
                      </span>
                    </span>
                  </label>
                ))}
              </div>
            )}

            {(listing?.skipped?.length || 0) > 0 && (
              <div style={{ marginTop: 8 }}>
                <button className="btn btn-ghost" style={{ padding: '2px 8px' }}
                  onClick={() => setShowSkipped((v) => !v)}>
                  {showSkipped ? '收起跳过原因' : `看被跳过的 ${listing?.skipped.length} 条`}
                </button>
                {showSkipped && (
                  <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 12, opacity: 0.75 }}>
                    {listing?.skipped.map((s) => (
                      <li key={s.row}>行 {s.row} · {s.title || '（无标题）'} —— {s.why}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        )}

        {mode === 'paste' && (
          <div className="panel">
            <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
              <input className="field" placeholder="标题（可空）" value={title}
                onChange={(e) => setTitle(e.target.value)} />
              <input className="field" placeholder="账号（可空）" value={account}
                onChange={(e) => setAccount(e.target.value)} />
            </div>
            <textarea className="field" style={{ minHeight: 180 }} value={body}
              placeholder="把对标账号的爆款正文整篇粘进来（没有阅读/倍数时情报卡会缺字段，拆解会提示依据不足）…"
              onChange={(e) => setBody(e.target.value)} />
          </div>
        )}

        <div style={{ marginTop: 12, display: 'flex', gap: 8 }}>
          <button className="btn btn-primary" disabled={loading || !canRun} onClick={() => void run()}>
            <IconSkills size={15} /> {loading ? '拆解中…（约 1-3 分钟）' : '开始拆解'}
          </button>
          {result && (
            <button className="btn btn-ghost"
              onClick={() => { setResult(null); setBody(''); setTitle(''); setAccount(''); }}>
              清空
            </button>
          )}
        </div>

        {error && <div className="hint hint-warn" style={{ marginTop: 12 }}>{error}</div>}

        {loading && (
          <div className="loading" style={{ padding: 40 }}>
            <div className="spinner" />AI 正在拆解并写入报告…
          </div>
        )}

        {result && !loading && (
          <>
            <div className="panel" style={{ marginTop: 18 }}>
              <div className="panel-title"><IconFire size={14} /> 拆解结果
                <span style={{ marginLeft: 'auto', fontSize: 12, opacity: 0.6 }}>
                  已落盘：{result.report}
                </span>
              </div>
              <div className="skill-body-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(result.result) }} />
            </div>

            {result.picks.length > 0 && (
              <div className="panel" style={{ marginTop: 14 }}>
                <div className="panel-title"><IconIdea size={14} /> 可选选题（点一条存进选题库）</div>
                {result.picks.map((p, i) => (
                  <div key={`${p.title}-${i}`}
                    style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '8px 0',
                             borderBottom: '1px solid rgba(0,0,0,0.06)' }}>
                    <span style={{ flex: 1 }}>
                      <span style={{ display: 'block' }}>{p.title}</span>
                      <span style={{ display: 'block', fontSize: 12, opacity: 0.65, marginTop: 2 }}>{p.point}</span>
                    </span>
                    <button className="btn btn-ghost" style={{ padding: '2px 8px', fontSize: 12 }}
                      onClick={() => void saveOne(p.title, p.point)}>存入</button>
                  </div>
                ))}
              </div>
            )}

            {(result.cards.openers.length + result.cards.templates.length) > 0 && (
              <div className="panel" style={{ marginTop: 14 }}>
                <div className="panel-title">
                  <IconLayers size={14} /> 素材卡候选（人工搬进 Vault，不要直接入库）
                </div>
                {[...result.cards.openers, ...result.cards.templates].map((c, i) => (
                  <div key={i} style={{ padding: '8px 0', borderBottom: '1px solid rgba(0,0,0,0.06)' }}>
                    <div style={{ whiteSpace: 'pre-wrap' }}>{c.content}</div>
                    <div style={{ fontSize: 12, opacity: 0.6, marginTop: 4 }}>
                      {c.来源} · {c.验证}
                      <button className="btn btn-ghost" style={{ marginLeft: 8, padding: '0 6px', fontSize: 12 }}
                        onClick={() => void copy(`${c.content}\n\n- ${c.来源}\n- 验证: ${c.验证}`)}>复制</button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>

      {toast && <div className="toast ok"><span className="toast-icon">✓</span>{toast}</div>}
    </div>
  );
}

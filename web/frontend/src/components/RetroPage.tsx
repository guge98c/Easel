import { useState, useEffect, useCallback } from 'react';
import {
  fetchRetroOverview, fetchRetroDue, retroSync, retroSetPrediction,
  retroCaptureSnapshot, retroGenerate, retroAddPublication,
  type RetroOverview, type RetroPublication, type RetroConclusion,
} from '../lib/api';
import { IconCalendar, IconCheck } from './icons';

/**
 * 数据复盘（T+N）
 * 发布台账来自 outputs/_schedule.json 的已发布条目，打开页面自动对账。
 * 规矩：快照只追加、T+7 定稿、跟这个号自己的基线比、没猜过就只记实绩。
 */

const TN_OPTIONS = ['T+1', 'T+7'];

const bucketColor = (bucket: string) => {
  if (bucket === '明显起量') return '#059669';
  if (bucket === '高于账号基线') return '#2563eb';
  if (bucket === '低于账号基线') return '#dc2626';
  if (bucket === '基线样本不足') return '#d97706';
  return 'var(--text-secondary)';
};

const emptyForm = () => ({
  tn: 'T+1', reads: '', likes: '', comments: '',
  collects: '', shares: '', follows: '', note: '',
});

export default function RetroPage() {
  const [records, setRecords] = useState<RetroPublication[]>([]);
  const [ov, setOv] = useState<RetroOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const [toast, setToast] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);

  // 正在编辑的那一条（'new' = 手工补录）
  const [editing, setEditing] = useState<string | null>(null);
  const [form, setForm] = useState(emptyForm());
  const [pred, setPred] = useState({ reads: '', note: '' });
  const [newPub, setNewPub] = useState({ title: '', platform: '公众号', published_at: '' });

  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 3200); };

  const load = useCallback(async () => {
    setLoading(true);
    setErr('');
    try {
      const [o, d] = await Promise.all([fetchRetroOverview(), fetchRetroDue()]);
      setOv(o);
      setRecords(d.records || []);
    } catch (e) {
      setErr('读取复盘台账失败：' + (e instanceof Error ? e.message : String(e)));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const doSync = async () => {
    try {
      const r = await retroSync();
      say(`对账完成：扫到 ${r.scanned} 条已发布，新进台账 ${r.added} 条`);
      await load();
    } catch (e) {
      say(e instanceof Error ? e.message : '对账失败');
    }
  };

  const openSnapshot = (rec: RetroPublication) => {
    const next = (rec.schedules || []).find((s) => s.status === 'PENDING');
    setEditing(rec.id);
    setForm({ ...emptyForm(), tn: next?.tn || 'T+1' });
    setPred({ reads: rec.prediction_reads == null ? '' : String(rec.prediction_reads),
      note: rec.prediction_note || '' });
  };

  const submitSnapshot = async (rec: RetroPublication) => {
    if (!form.reads && !form.likes) { say('至少填阅读数'); return; }
    setBusyId(rec.id);
    try {
      await retroCaptureSnapshot(rec.id, {
        tn: form.tn,
        reads: Number(form.reads) || 0,
        likes: Number(form.likes) || 0,
        comments: Number(form.comments) || 0,
        collects: Number(form.collects) || 0,
        shares: Number(form.shares) || 0,
        follows: Number(form.follows) || 0,
        note: form.note,
      });
      setEditing(null);
      say(`${form.tn} 快照已记`);
      await load();
    } catch (e) {
      say(e instanceof Error ? e.message : '录入失败');
    } finally {
      setBusyId(null);
    }
  };

  const submitPrediction = async (rec: RetroPublication) => {
    setBusyId(rec.id);
    try {
      const raw = pred.reads.trim();
      await retroSetPrediction(rec.id, raw === '' ? null : Number(raw), pred.note);
      say(raw === '' ? '已撤掉预测，只记实绩' : '预测已存');
      setEditing(null);
      await load();
    } catch (e) {
      say(e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusyId(null);
    }
  };

  const doGenerate = async (rec: RetroPublication) => {
    setBusyId(rec.id);
    try {
      const r = await retroGenerate(rec.id);
      say(r.deduplicated ? '这组数据已经复盘过，没有重复生成' : r.note);
      await load();
    } catch (e) {
      say(e instanceof Error ? e.message : '生成失败');
    } finally {
      setBusyId(null);
    }
  };

  const submitNew = async () => {
    if (!newPub.title.trim()) { say('标题必填'); return; }
    try {
      await retroAddPublication({
        title: newPub.title.trim(),
        platform: newPub.platform.trim() || '公众号',
        published_at: newPub.published_at.trim(),
      });
      setEditing(null);
      setNewPub({ title: '', platform: '公众号', published_at: '' });
      say('已补进台账');
      await load();
    } catch (e) {
      say(e instanceof Error ? e.message : '补录失败');
    }
  };

  const renderReport = (c: RetroConclusion) => (
    <div style={{ marginTop: 8, padding: '8px 10px', borderRadius: 8,
      background: 'var(--surface-2, rgba(0,0,0,.03))', fontSize: 12.5, lineHeight: 1.75 }}>
      <div>
        <b style={{ color: bucketColor(c.actual.bucket) }}>{c.actual.bucket}</b>
        {c.actual.bucket_ratio != null && <span> · {c.actual.bucket_ratio} 倍</span>}
        <span style={{ opacity: 0.7 }}> · {c.stage === 'FINAL' ? 'T+7 定稿' : '阶段复盘'}</span>
      </div>
      {c.actual.bucket_reason && <div style={{ opacity: 0.75 }}>{c.actual.bucket_reason}</div>}
      <div>
        阅读 {c.actual.reads} · 赞 {c.actual.likes} · 评 {c.actual.comments}
        {' '}· 收藏 {c.actual.collects} · 转发 {c.actual.shares}
        {' '}· 互动率 {c.actual.engagement_rate}%
      </div>
      {c.prediction
        ? <div style={{ opacity: 0.8 }}>{c.prediction.text}（{c.prediction.verdict}）</div>
        : <div style={{ opacity: 0.6 }}>发布前没猜过，只记实绩</div>}
    </div>
  );

  return (
    <div className="page-scroll">
      <div className="page-head">
        <div>
          <h1 className="page-title">数据复盘</h1>
          <p className="page-subtitle">
            发布后的真实数据回到这里。T+1 看首日，T+7 定稿，跟这个号自己的基线比，不用绝对阈值。
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn btn-ghost" onClick={doSync} disabled={loading}>同步发布台账</button>
          <button className="btn btn-primary" onClick={() => {
            setEditing('new');
            setNewPub({ title: '', platform: '公众号', published_at: '' });
          }}>手工补录</button>
        </div>
      </div>

      <div style={{ maxWidth: 1100, margin: '0 auto' }}>
      {ov && (
        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 13, margin: '4px 0 14px' }}>
          <span>台账 <b>{ov.publications}</b> 条</span>
          <span>待录快照 <b style={{ color: ov.snapshots_pending ? '#d97706' : 'inherit' }}>{ov.snapshots_pending}</b> 个</span>
          <span>已完成复盘 <b>{ov.retros_completed}</b> 条</span>
          <span>
            基线样本 <b>{ov.baseline_sample}</b> 条
            {ov.baseline_ready
              ? <span style={{ color: '#059669' }}> · 已可出档位</span>
              : <span style={{ color: '#d97706' }}> · 满 5 条才出档位</span>}
          </span>
        </div>
      )}

      {err && <div className="notice-error" style={{ marginBottom: 12 }}>{err}</div>}

      {editing === 'new' && (
        <div className="card" style={{ padding: 14, marginBottom: 14 }}>
          <div style={{ fontWeight: 600, marginBottom: 8 }}>补一条发布记录</div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <input className="field" style={{ flex: 2, minWidth: 200 }} placeholder="文章标题（必填）"
              value={newPub.title} onChange={(e) => setNewPub((v) => ({ ...v, title: e.target.value }))} />
            <input className="field" style={{ flex: 1, minWidth: 110 }} placeholder="平台，默认公众号"
              value={newPub.platform} onChange={(e) => setNewPub((v) => ({ ...v, platform: e.target.value }))} />
            <input className="field" style={{ width: 190 }} placeholder="发布时间 2026-12-16 10:00"
              value={newPub.published_at} onChange={(e) => setNewPub((v) => ({ ...v, published_at: e.target.value }))} />
            <button className="btn btn-primary" onClick={submitNew}>存进台账</button>
            <button className="btn btn-ghost" onClick={() => setEditing(null)}>取消</button>
          </div>
          <div style={{ fontSize: 12, opacity: 0.65, marginTop: 6 }}>
            发布时间留空就用当前时间。存进去会自动排 T+1 和 T+7 两个待办。
          </div>
        </div>
      )}

      {loading && <div className="dash-empty">读取中…</div>}
      {!loading && !err && records.length === 0 && (
        <div className="dash-empty">
          台账还是空的。发布中心发成功一条，系统会自动对账进来；也可以点右上角「手工补录」。
        </div>
      )}

      {records.map((rec) => {
        const report = rec.latest_report?.conclusion || null;
        return (
          <div key={rec.id} className="card" style={{ padding: 14, marginBottom: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 600 }}>{rec.title}</span>
              <span style={{ fontSize: 12, opacity: 0.65 }}>
                {rec.platform} · {rec.published_at?.slice(0, 16)}
              </span>
              {(rec.schedules || []).map((s) => (
                <span key={s.id} style={{
                  fontSize: 11, padding: '1px 8px', borderRadius: 999,
                  background: s.status === 'CAPTURED' ? 'rgba(5,150,105,.12)' : 'rgba(217,119,6,.12)',
                  color: s.status === 'CAPTURED' ? '#059669' : '#b45309',
                }}>{s.tn} {s.status === 'CAPTURED' ? '已录' : '待录'}</span>
              ))}
            </div>

            {(rec.snapshots || []).length > 0 && (
              <div style={{ fontSize: 12, opacity: 0.8, marginTop: 6 }}>
                {rec.snapshots.map((s) =>
                  `${s.tn}：阅读 ${s.reads} 赞 ${s.likes} 评 ${s.comments} 收藏 ${s.collects} 转 ${s.shares}`).join('　｜　')}
              </div>
            )}

            {report && renderReport(report)}

            <div style={{ display: 'flex', gap: 8, marginTop: 10, flexWrap: 'wrap' }}>
              <button className="btn btn-sm" onClick={() => openSnapshot(rec)}>
                <IconCalendar size={13} /> 录快照
              </button>
              <button className="btn btn-sm btn-ghost" disabled={busyId === rec.id}
                onClick={() => doGenerate(rec)}>
                <IconCheck size={13} /> 生成复盘
              </button>
              <span style={{ fontSize: 12, opacity: 0.6, alignSelf: 'center' }}>
                {rec.prediction_reads == null
                  ? '发布前没猜过'
                  : `发布前猜 ${rec.prediction_reads}`}
              </span>
            </div>

            {editing === rec.id && (
              <div style={{ marginTop: 12, paddingTop: 12, borderTop: '1px solid var(--border)' }}>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
                  <span style={{ fontSize: 12, opacity: 0.8 }}>时点</span>
                  {TN_OPTIONS.map((t) => (
                    <button key={t} className={`btn btn-sm ${form.tn === t ? 'btn-primary' : 'btn-ghost'}`}
                      onClick={() => setForm((v) => ({ ...v, tn: t }))}>{t}</button>
                  ))}
                  <span style={{ fontSize: 12, opacity: 0.55 }}>
                    两个时点各录一次；T+7 录完复盘自动升定稿
                  </span>
                </div>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {([['reads', '阅读'], ['likes', '赞'], ['comments', '评论'],
                     ['collects', '收藏'], ['shares', '转发'], ['follows', '涨粉']] as const).map(([k, label]) => (
                    <input key={k} type="number" className="field" style={{ width: 92 }}
                      placeholder={label} value={form[k]}
                      onChange={(e) => setForm((v) => ({ ...v, [k]: e.target.value }))} />
                  ))}
                  <input className="field" style={{ flex: 1, minWidth: 160 }} placeholder="备注（可选）"
                    value={form.note} onChange={(e) => setForm((v) => ({ ...v, note: e.target.value }))} />
                  <button className="btn btn-primary" disabled={busyId === rec.id}
                    onClick={() => submitSnapshot(rec)}>存快照</button>
                </div>

                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 10 }}>
                  <span style={{ fontSize: 12, opacity: 0.8 }}>发布前猜的阅读数</span>
                  <input type="number" className="field" style={{ width: 110 }} placeholder="留空＝不猜"
                    value={pred.reads} onChange={(e) => setPred((v) => ({ ...v, reads: e.target.value }))} />
                  <input className="field" style={{ flex: 1, minWidth: 150 }} placeholder="猜的依据（可选）"
                    value={pred.note} onChange={(e) => setPred((v) => ({ ...v, note: e.target.value }))} />
                  <button className="btn btn-sm btn-ghost" disabled={busyId === rec.id}
                    onClick={() => submitPrediction(rec)}>存预测</button>
                  <button className="btn btn-sm btn-ghost" onClick={() => setEditing(null)}>收起</button>
                </div>
              </div>
            )}
          </div>
        );
      })}
      </div>

      {toast && <div className="toast ok"><span className="toast-icon">✓</span>{toast}</div>}
    </div>
  );
}
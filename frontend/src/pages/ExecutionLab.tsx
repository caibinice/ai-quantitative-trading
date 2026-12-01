import { useState } from 'react'
import { ArrowRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { PageHeader } from '../components/PageHeader'
import { formatNumber } from '../api'
import { tr } from '../i18n'

const cases = [
  { label: '容量不足，部分成交', requested: 600, filled: 400, price: 10.1, close: 10.4, fee: 5 },
  { label: '开盘涨停，整单拒绝', requested: 600, filled: 0, price: null, close: 11, fee: 0 },
  { label: '换手预算限制成交', requested: 600, filled: 100, price: 10, close: 10.4, fee: 5, cap: 0.12 },
]
const initialCash = 10000
const fields = ['收盘持仓减目标（股）', '期末现金（元）', '期末净值（元）']

export default function ExecutionLab() {
  const [caseIndex, choose] = useState(0)
  const [event, pick] = useState('')
  const [answers, setAnswers] = useState(['', '', ''])
  const [graded, grade] = useState(false)
  const sample = cases[caseIndex]
  const cash = initialCash - sample.filled * (sample.price ?? 0) - sample.fee
  const equity = cash + sample.filled * sample.close
  const expected = [sample.filled - sample.requested, cash, equity]
  const checks = answers.map((value, index) => value.trim() !== '' && Math.abs(Number(value) - expected[index]) < 0.005)
  const passed = event === 'A' && checks.every(Boolean)
  function changeCase(index: number) {
    choose(index); pick(''); setAnswers(['', '', '']); grade(false)
  }
  return <div className="notebook">
    <Link className="chapter-home-link" to="/learn">← {tr('学习学院')}</Link>
    <PageHeader eyebrow="EXECUTION NOTEBOOK / 01" title={tr('从冻结信号到收盘对账')}
      description={tr('教学算例，不读取账户，也不提交委托。你要交付四个答案：可用事件、持仓偏离、结余现金和净值。')} />
    <div className="lab-columns">
      <section className="panel field-guide lab-record">
        <span className="section-kicker">01 / {tr('原始记录')}</span>
        <h2>{tr('先读证据，再算结果')}</h2>
        <label className="field"><span>{tr('选择成交情景')}</span><select value={caseIndex} onChange={e => changeCase(Number(e.target.value))}>
          {cases.map((c, i) => <option value={i} key={c.label}>{tr(c.label)}</option>)}</select></label>
        <h3>{tr('T 日：收盘决策，截止 15:00')}</h3>
        <table><caption>{tr('同一交易日，北京时间')}</caption>
          <thead><tr>{['事件', '发布', '采集', '模型完成'].map(key => <th key={key}>{tr(key)}</th>)}</tr></thead>
          <tbody><tr><th>A</th><td>14:42</td><td>14:48</td><td>14:56</td></tr>
            <tr><th>B</th><td>14:58</td><td>14:59</td><td>15:03</td></tr></tbody></table>
        <p>{tr('账户起初全是现金，没有持仓。以下目标已经冻结；本题不要求从新闻反推选股规则。')}</p>
        <h3>{tr('T+1 日：模拟委托与收盘估值')}</h3>
        <dl className="lab-tape">{[
          ['期初现金（元）', initialCash], ['冻结目标（股）', sample.requested], ['实际买入（股）', sample.filled],
          ['模拟成交价（元）', sample.price], ['当日收盘价（元）', sample.close], ['费用合计（元）', sample.fee],
        ].map(([label, value]) => <div key={label}><dt>{tr(String(label))}</dt><dd>{formatNumber(value as number | null)}</dd></div>)}</dl>
        {sample.cap && <p>{tr('本例的双边预算是昨收净值的 12%。没有卖单，1,200 元预算按每股 10 元最多买 120 股；按 100 股整手申报，只能成交 100 股。佣金扣现金，不占成交额预算。')}</p>}
        <small>{tr('本例没有分红、锁定股份或应付税款。拒单没有成交价，不收成交佣金。')}</small>
      </section>
      <form className="panel field-guide lab-check" onSubmit={e => { e.preventDefault(); grade(true) }}>
        <span className="section-kicker">02 / {tr('独立核算')}</span><h2>{tr('填一份日终对账单')}</h2>
        <label className="field"><span>{tr('收盘时可用的 AI 事件')}</span>
          <select required value={event} onChange={e => { pick(e.target.value); grade(false) }}>
            <option value="">{tr('请选择')}</option><option value="A">A</option><option value="B">B</option><option value="both">A + B</option>
          </select></label>
        {fields.map((label, i) => <label className="field" key={label}><span>{tr(label)}</span>
          <input type="number" step={i === 0 ? 1 : '0.01'} required value={answers[i]}
            onChange={e => { setAnswers(answers.map((v, j) => j === i ? e.target.value : v)); grade(false) }} /></label>)}
        <button className="button primary">{tr('核对答案')}</button>
        {graded && <div className="lab-feedback" role="status"><strong>{tr(passed ? '四项都对上了' : '还有项目没有对上')}</strong>
          <ul>{(passed ? [
            '事件要等发布、采集、模型完成三者都已发生才可用。',
            '订单决定股数和现金，收盘价只给实际持仓估值。',
          ] : [
            ...(event !== 'A' ? ['检查最晚的时钟：B 的分析在 15:03 才完成。'] : []),
            ...(!checks[0] ? ['偏离带正负号：期末实际股数减去昨天冻结的目标。'] : []),
            ...(!checks[1] ? ['现金只扣实际成交金额和费用，未成交部分仍是现金。'] : []),
            ...(!checks[2] ? ['净值等于期末现金加实际股数乘收盘价；不要再扣一次费用。'] : []),
          ]).map(line => <li key={line}>{tr(line)}</li>)}</ul>
          {passed && <code>{formatNumber(cash)} + {sample.filled} × {sample.close} = {formatNumber(equity)}</code>}
        </div>}
      </form>
    </div>
    <section className="panel field-guide"><span className="section-kicker">03 / {tr('迁移到实际记录')}</span>
      <h2>{tr('打开纸面组合后，先对哪两天？')}</h2>
      <p>{tr('用上一交易日冻结的目标核对今天收盘的股份，不要拿今天刚冻结的明日目标来比。真实账本还可能有锁定股、应收或应付款。若今天没有调仓指令，目标偏离应留空，而不是写零。')}</p>
      <div className="guide-links"><Link className="button" to="/paper">{tr('查看纸面账本')} <ArrowRight size={15} /></Link>
        <Link to="/learn/sentiment-llm">{tr('复习舆情因子')}</Link><Link to="/practice">{tr('实战研究台')}</Link></div></section>
  </div>
}

import {
  ArrowRight,
  Code2,
  FlaskConical,
  GraduationCap,
  RotateCcw,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { PageHeader } from '../components/PageHeader'
import {
  learningChapters as sourceLearningChapters,
  learningStages as sourceLearningStages,
  totalChecklistItems,
} from '../learning/curriculum'
import { localizeLearning } from '../learning/localizeLearning'
import { useLearningProgress } from '../learning/useLearningProgress'
import { localize, tr } from '../i18n'

const glossary = [
  {
    term: '量化研究',
    definition: '把投资假设写成数据、规则和实验，用可重复证据判断它是否值得继续。',
  },
  {
    term: 'AI 量化',
    definition: '用 AI 辅助开发、处理文本或建模；AI 是工具和因子来源，不是收益保证。',
  },
  {
    term: 'Web3',
    definition: '围绕区块链、链上资产和去中心化协议的技术生态，与量化是不同维度。',
  },
  {
    term: '可信回测',
    definition: '严格遵守信息可得时间、执行延迟、成本和独立样本外验证的历史模拟。',
  },
]

export function LearningHome() {
  const learningChapters = localizeLearning(sourceLearningChapters)
  const learningStages = localizeLearning(sourceLearningStages)
  const localizedGlossary = localizeLearning(glossary)
  const {
    summary, progress,
    chapterCompleted,
    resetProgress,
    syncState,
  } = useLearningProgress()

  const nextChapter = learningChapters.find(chapter =>
    chapterCompleted(chapter.id) < chapter.checklist.length || (progress.quizScores[chapter.id] ?? 0) < 2)
  const hasProgress = summary.completedChecklist > 0 || Object.keys(progress.quizScores).length > 0

  const handleReset = () => {
    if (window.confirm(tr('这会重置此站点的共享学习进度，包括其他设备上的清单和测验。继续吗？'))) {
      resetProgress()
    }
  }

  return (
    <>
      <PageHeader
        eyebrow="Developer quant academy"
        title={tr("软件开发者的量化交易实战手册")}
        description={localize({
          'zh-CN': `专为具备编程思维的软件开发者设计：五个阶段、${learningChapters.length} 个循序渐进章节。从市场交易常识与时间序列清洗，到因子构建、大模型舆情分析、样本外 Walk-forward 验证与量化工程体系。`,
          en: `Designed for software developers: five stages and ${learningChapters.length} progressive chapters, from market mechanics and time-series cleaning to factor construction, LLM sentiment analysis, walk-forward validation, and production-grade quantitative research.`,
          ja: `ソフトウェア開発者向けに、5つのステージと${learningChapters.length}章を用意しました。市場の仕組みと時系列データの整備から、ファクター構築、LLMセンチメント分析、ウォークフォワード検証、クオンツリサーチの実装まで段階的に学べます。`,
        })}
        actions={(
          <>
            <button className="button" onClick={handleReset}>
              <RotateCcw size={15} /> {tr("重置进度")}
            </button>
            <Link className="button primary" to={nextChapter ? `/learn/${nextChapter.id}` : "/learn/labs/execution-audit"}>
              {tr(!nextChapter ? "进入对账练习" : hasProgress ? "继续未完成章节" : "开始第一章")} <ArrowRight size={15} />
            </Link>
          </>
        )}
      />

      <section className="learning-hero panel">
        <div className="learning-hero-copy">
          <span className="section-kicker">EXECUTION NOTEBOOK / 01</span>
          <h2>{tr('从冻结信号到收盘对账')}</h2>
          <p>{tr('拿一张模拟委托单，先判断哪条新闻赶得上收盘决策，再核对次日成交和期末净值。算完可以直接去纸面组合核对相同字段。')}</p>
          <Link className="button" to="/learn/labs/execution-audit">{tr('进入对账练习')} <ArrowRight size={15} /></Link>
        </div>
        <div className="learning-progress-orbit">
          <div className="progress-ring" style={{ '--progress': `${summary.percent * 3.6}deg` } as React.CSSProperties}>
            <div><strong>{summary.percent}%</strong><span>{tr("总进度")}</span></div>
          </div>
          <div className="learning-progress-meta">
            <span><b>{summary.completedChecklist}</b> / {totalChecklistItems} Checklist</span>
            <span><b>{summary.passedQuizzes}</b> / {learningChapters.length} {tr("测验通过")}</span>
            <span className={`progress-sync ${syncState}`}>
              {syncState === 'loading' && tr('正在读取云端进度')}
              {syncState === 'saving' && tr('正在保存到 MySQL')}
              {syncState === 'synced' && tr('已同步站点共享进度')}
              {syncState === 'offline' && tr('离线缓存，稍后重试')}
            </span>
          </div>
        </div>
      </section>

      <section className="learning-section-head">
        <div>
          <span className="section-kicker">FIVE-STAGE ROADMAP</span>
          <h2>{tr("进阶训练 1 → 2 → 3 → 4 → 5")}</h2>
        </div>
        <p>{tr("第一阶段先补股票/K 线常识和项目地图；随后学习数据、策略、AI 验证与工程化。")}</p>
      </section>

      <section className="stage-roadmap">
        {learningStages.map((stage) => {
          const chapters = learningChapters.filter((chapter) => chapter.stage === stage.id)
          const stageTotal = chapters.reduce((total, chapter) => total + chapter.checklist.length, 0)
          const stageDone = chapters.reduce(
            (total, chapter) => total + chapterCompleted(chapter.id),
            0,
          )
          const stagePercent = Math.round((stageDone / stageTotal) * 100)
          return (
            <article className="stage-card panel" key={stage.id}>
              <div className="stage-number">{String(stage.id).padStart(2, '0')}</div>
              <div className="stage-card-head">
                <span>{tr("阶段")} {stage.id}</span>
                <b>{stagePercent}%</b>
              </div>
              <h3>{stage.title}</h3>
              <strong>{stage.subtitle}</strong>
              <p>{stage.goal}</p>
              <div className="stage-progress"><i style={{ width: `${stagePercent}%` }} /></div>
              <div className="stage-chapters">
                {chapters.map((chapter) => {
                  const done = chapterCompleted(chapter.id)
                  return (
                    <Link to={`/learn/${chapter.id}`} key={chapter.id}>
                      <span>{String(chapter.order).padStart(2, '0')}</span>
                      <div><strong>{chapter.title}</strong><small>{done}/{chapter.checklist.length} {tr("已完成")}</small></div>
                      <ArrowRight size={14} />
                    </Link>
                  )
                })}
              </div>
            </article>
          )
        })}
      </section>

      <section className="learning-bottom-grid">
        <article className="panel glossary-panel">
          <div className="panel-head">
            <div><span className="section-kicker">FIRST PRINCIPLES</span><h2>{tr("开始前先分清四个词")}</h2></div>
          </div>
          <div className="glossary-grid">
            {localizedGlossary.map((item) => (
              <div key={item.term}><strong>{item.term}</strong><p>{item.definition}</p></div>
            ))}
          </div>
        </article>

        <article className="panel outcome-panel">
          <GraduationCap size={27} />
          <span className="section-kicker">FINAL OUTCOME</span>
          <h2>{tr("最终成果：一份可信的双因子研究")}</h2>
          <p>
            {tr("用真实日历、点时财务、指数基准和新闻情绪完成策略；扣除成本，运行 Walk-forward， 写出能复现、能被否定、明确列出局限的研究报告。")}
          </p>
          <div className="outcome-actions">
            <Link className="button" to="/learn/capstone"><FlaskConical size={15} /> {tr("查看毕业要求")}</Link>
            <code><Code2 size={13} /> pwsh -File scripts\check.ps1</code>
          </div>
        </article>
      </section>
    </>
  )
}

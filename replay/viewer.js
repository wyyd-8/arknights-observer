import { render } from '/vendor/preact.module.js';
import { html, HexBadge, Icon, BondDisc } from '/js/ui/components.js';
import { useEffect, useState } from '/vendor/hooks.module.js';
import { BondLackTag } from '/js/ui/matchInfo.js';
import { StageMap, stagePreviewChoice } from '/js/ui/stagePreview.js';
import { loadStageThumb } from '/js/ui/stageThumb.js';
import { bondIconUrl, chessAvatarUrl, enemyIconUrl, factionIconUrl } from '/js/ui/assetUrls.js';
import { createFallbackView } from '/js/ui/fallbackField.js';
import { ChessCard, ItemCard, EmptyCard } from '/js/ui/shopBar.js';
import { TopBar } from '/js/ui/hud.js';
import { TeamPanel } from '/js/ui/teamPanel.js';
import { resolveSpCard } from '/js/ui/choiceOverlay.js';
import { BondStrip } from '/js/ui/bondStrip.js';
import { DetailPanel, resolveDetail } from '/js/ui/detailPanel.js';
import { BandIcon, RichText } from '/js/ui/gameComponents.js';
import { hudPadding, hudBands } from '/js/ui/fieldHost.js';
import { data } from '/js/data.js';
import { createAssets } from '/js/assets.js';
import { standInRecord, unitForm } from '/shared/standIn.js';
import { meleeOnHighGround } from '/shared/highGround.js';

const el = id => document.getElementById(id);
const exitReplay = window.MobileObserver ? () => history.back()
  : () => window.close();
el('history-details').onclick = ({currentTarget}) => {
  const open = currentTarget.parentElement.classList.toggle('details-open');
  currentTarget.setAttribute('aria-expanded', String(open));
};
el('rail-toggle').onclick = event => {
  const closed = document.documentElement.classList.toggle('rail-closed');
  event.currentTarget.textContent = closed ? '展开时间线' : '收起时间线';
  event.currentTarget.setAttribute('aria-expanded', String(!closed));
  window.dispatchEvent(new Event('resize'));
};
// PC board coordinates, in clockwise order from the top of the screen.
const facings = [
  { dir: 'UP', label: '上' }, { dir: 'RIGHT', label: '右' },
  { dir: 'DOWN', label: '下' }, { dir: 'LEFT', label: '左' }
];
function actionLabel(action) {
  if (!/^(移动|换位|转向)\s/.test(action)) return action;
  return action.replace(/\(([2-5]), ([2-9]|10), ([0-3])\)/g,
    (_, row, col, facing) => `(${row}, ${col}, ${facings[facing].label})`);
}
async function read(url) {
  const response = await fetch(url);
  if (!response.ok) throw Error(`读取 ${url} 失败（${response.status}）`);
  return response.json();
}

function SelectionResult({ frame, team, myId, enemies, onNext, hasNext }) {
  const [expanded, setExpanded] = useState(false);
  const { cards, picks } = frame.selection;
  const labels = { bounty: '奖励怪', item: '装备', tactic: '特殊效果' };
  const singleKind = cards.every(c => c.kind === cards[0].kind);
  const playerLabel = p => {
    const duplicate = team.some(other => other !== p && other.name === p.name);
    return (p.name || (p.seat+1)+' 号位') + (duplicate ? '（'+(p.seat+1)+' 号位）' : '') + (p.playerId === myId ? '（我）' : '');
  };
  const missing = team.filter(p => p.lp > 0 && picks[p.playerId] == null);
  return html`<div class="selection-inner" data-expanded=${String(expanded)}><header><small>第 ${frame.round} 回合</small>
    <h2>${singleKind ? labels[cards[0].kind]+'选择结果' : '轮选结果'}</h2>
    <div class="selection-tools"><button aria-expanded=${String(expanded)} aria-controls="selection-cards"
      onClick=${() => setExpanded(!expanded)}>${expanded ? '收起说明' : '完整说明'}</button>
      ${hasNext && html`<button onClick=${onNext}>下一步 →</button>`}</div></header>
    <div class="selection-cards" id="selection-cards">${cards.map((card, slot) => {
      const info = resolveSpCard(card.kind === 'item' ? { ...card, itemId: card.id } :
        { ...card, effectId: card.id }, card.kind);
      const owners = team.filter(p => picks[p.playerId] === slot);
      const mine = owners.some(p => p.playerId === myId);
      const unpicked = !owners.length && !missing.length;
      const ownerClass = mine ? 'mine' : 'taken';
      const enemy = enemies[card.enemyKey]?.name;
      return html`<article key=${slot} class=${owners.length ? ownerClass : unpicked ? 'unpicked' : ''}>
        <div class="selection-card-head">${info.icon && html`<img src=${info.icon} alt="" />`}
          <div><small>${labels[card.kind]}${enemy ? ' · '+enemy : ''}</small><h3>${info.name}</h3></div></div>
        <${RichText} class="selection-desc" text=${info.desc} />
        <footer>${owners.length ? owners.map(playerLabel).join('、') : unpicked ? '无人选择' : '未记录领取'}</footer>
      </article>`;
    })}</div>
    ${missing.length > 0 && html`<p>未记录选择　${missing.map(playerLabel).join('、')}</p>`}</div>`;
}

function BondChanges({ row, playerName }) {
  const changes = row?.bondChanges;
  let empty = '缺少战前和战后快照';
  if (Array.isArray(changes)) empty = row.bondSource ? '末战未记录到层数变化' : '本轮层数无变化';
  else if (row?.hasPreBonds) empty = '缺少战后快照';
  else if (row?.hasPostBonds) empty = '缺少战前快照';
  return html`<h3>盟约层数变化</h3><p class="bond-owner">${playerName}${row?.bondSource ? ' · ' + row.bondSource : ''}</p>
    ${changes?.length ? html`<ul>${changes.map(({ name, before, after }) => html`
      <li key=${name}><span>${name}</span><span>${before} → ${after}</span>
        <b class=${after > before ? 'gain' : 'loss'}>${after > before ? '+' : '−'}${Math.abs(after - before)}</b></li>`)}</ul>` : html`<p>${empty}</p>`}`;
}

function OpeningMap({ stage, assets, local }) {
  const [shot, setShot] = useState(null);
  const choice = stagePreviewChoice({ ui: assets.ui, localGroups: local.groups }, stage.id, { webgl2: true });
  useEffect(() => {
    if (choice.kind !== 'render') return;
    let showing = true;
    loadStageThumb(stage.id, { stage, quality: 'high', dpr: 2 }).then(result => {
      if (showing) setShot(result);
    });
    return () => { showing = false; };
  }, [stage.id, choice.kind]);
  return html`<div class="opening-map" role="img" aria-label=${stage.name}>
    <${StageMap} stage=${stage} choice=${choice} shot=${shot} />
  </div>`;
}

function OpeningBriefing({ info, values, assets, stage, local }) {
  if (!info) return html`<p class="brief-empty">这段录像缺少开局信息。</p>`;
  const mode = values.config.modes[info.mode];
  const filteredIds = new Set(info.bondFilter || []);
  const bonds = (mode?.activeBondIds || []).map(id => values.bonds[id]).filter(Boolean)
    .sort((a, b) => Number(filteredIds.has(a.bondId)) - Number(filteredIds.has(b.bondId)));
  function discs(title, bonds, addon) {
    return html`<section><h3>${title}${addon && html`<small><${BondLackTag} />部分盟约所含干员阵容不完整</small>`}</h3>
      ${mode && Array.isArray(info.bondFilter) ? html`<div class="opening-discs">${bonds.map(bond => {
        const filtered = filteredIds.has(bond.bondId);
        const status = filtered ? '部分盟约所含干员阵容不完整' : '阵容完整';
        return html`<${BondDisc} key=${bond.bondId} name=${bond.name} title=${bond.name + ' · ' + status}
          icon=${bondIconUrl(assets, bond.bondId)} active=${!filtered} cross=${false}
          tag=${filtered && html`<${BondLackTag} />`} maxTier=${1} />`;
      })}</div>` : html`<p>未记录</p>`}
    </section>`;
  }
  const bossIds = info.bosses || [];
  return html`<div class="opening-columns">
    <div class="opening-bonds">
      ${discs('核心盟约', bonds.filter(b => b.isCore), false)}
      ${discs('附加盟约', bonds.filter(b => !b.isCore), true)}
    </div>
    <div class="opening-enemies">
      ${stage && html`<${OpeningMap} stage=${stage} assets=${assets} local=${local} />`}
      <section aria-label="敌方领袖">${bossIds.some(Boolean) ? bossIds.map((id, i) => {
        if (!id) return null;
        const boss = values.bosses[id];
        const round = i ? mode?.hiddenRound : mode?.bossRound;
        const src = enemyIconUrl(assets, boss?.enemyKey);
        return html`<div class="opening-boss" key=${i}>
          ${src && html`<img src=${src} alt="" />`}
          <div><small>敌方领袖${round > 0 && ` · 第 ${round} 回合`}</small><b>${boss?.name || id}</b></div>
        </div>`;
      }) : html`<p>未记录</p>`}</section>
      <section aria-label="特训敌人">${info.enemyTypes?.length ? info.enemyTypes.map(id => {
        const type = values.factions.types[id];
        const src = factionIconUrl(assets, type?.icon);
        return html`<div class="opening-faction" key=${id} title=${type?.desc}>${src && html`<img src=${src} alt="" />`}
          <b>${type?.name || id}</b></div>`;
      }) : html`<p>${info.enemyTypes ? '无' : '未记录'}</p>`}</section>
    </div>
  </div>`;
}

function BossRoundReview({ report, watchedId, myId, playerName }) {
  const home = watchedId === myId;
  const review = report.bossReview;
  // Archived broadcasts contain their display text but no event code.
  const notices = (review?.notices || []).filter(n =>
    /^(?:对领袖伤害超过 \d+%|干员伤害达到 [\d,]+)$/.test(n.text) && (home || String(n.seat) === watchedId));
  const damage = review?.localDamage;
  const ranking = home && String(damage?.seat) === myId ? damage.ranking : null;
  const total = ranking?.reduce((sum, [, amount]) => sum + amount, 0) || 0;
  const hp = report.players[myId];
  return html`<div class="boss-review">
    <section><h3>${home ? '玩家播报' : playerName + '的播报'}</h3>
      ${notices.length ? html`<ul class="boss-notices">${notices.map(n => html`<li>
        <time>${n.time}</time><span>${home && html`<b>${n.player}　</b>`}${n.text}</span></li>`)}</ul>`
        : html`<p>${review ? '未记录到播报' : '缺少首领战回顾记录'}</p>`}
    </section>
    ${home && html`<section><h3>本机伤害来源</h3>
      ${ranking?.length ? html`<p>对首领已记录伤害　<strong>${total.toLocaleString('zh-CN')}</strong></p>
        <ol class="boss-ranking">${ranking.map(([name, amount]) => html`<li key=${name}><span>${name}</span>
          <b>${amount.toLocaleString('zh-CN')}</b><span>${total ? (100 * amount / total).toFixed(2) + '%' : '—'}</span></li>`)}</ol>`
        : html`<p>未记录到本机伤害</p>`}
      ${hp?.after != null && hp.before > hp.after && html`<p class="report-loss">本机扣血　−${hp.before - hp.after}（${hp.before} → ${hp.after}）</p>`}
    </section>`}
  </div>`;
}

function ReplayBand({ band, state, events, effects }) {
  const effect = n => effects['aceffect_band_' + n] || { name: '指令 #' + n };
  const current = state.bandEffect != null ? effect(state.bandEffect) : null;
  if (!band && !current && !events?.length && !state.bandChoices?.length) return null;
  const chosen = current?.name || band?.effectName || '分队效果';
  const options = (state.bandChoices || []).map(effect);
  return html`<aside class="replay-band" aria-label="分队效果">
    <details><summary>
      ${band && html`<${BandIcon} bandId=${band.bandId} size="sm" />`}
      <span><small>${band?.name || '分队效果'}</small><b>${chosen}</b></span>
    </summary><div class="band-description">
      ${band && html`<${RichText} as="p" text=${band.descRaw || band.desc} />`}
      ${current && band?.effectId !== current.effectId && html`<${RichText} as="p" text=${current.descRaw || current.desc || current.name} />`}
      ${options.length > 0 && html`<p>待选指令　${options.map(o => o.name).join(' / ')}</p>`}
    </div></details>
    ${events?.map(e => html`<div class="band-trigger">${e.name} → ${e.target}</div>`)}
  </aside>`;
}

function ReplayShop({ state, priv, slots, deployCap, onInspect }) {
  const { level, money, upgradePrice, refreshPrice } = state;
  const max = level >= 6;
  const levelClass = max ? 'is-max' : upgradePrice > money ? 'is-disabled' : '';
  return html`<section class="shopbar" aria-label="调配中心">
    <div class="shopbar__tools">
      ${Number.isInteger(deployCap) && html`<span class="shopbar__remain">剩余可放置角色：<b>${Math.max(0, deployCap - priv.board.length)}</b></span>`}
      <span class="toolbtn toolbtn--ice"><${Icon} name="snow" />冻结</span>
      <span class="toolbtn toolbtn--amber"><${Icon} name="refresh" />刷新
        <${HexBadge} value=${refreshPrice ?? '—'} size="sm" tone="gold" /></span>
    </div>
    <div class="shopbar__row">
      <div class=${'lvcard ' + levelClass}>
        ${!max && html`<${HexBadge} value=${upgradePrice ?? '—'} size="md" tone=${upgradePrice > money ? 'dark' : 'gold'} class="lvcard__price" />`}
        <span class="lvcard__frame"><small class="lvcard__micro">LEVEL</small><b class="lvcard__num num">${level}</b></span>
        <span class="lvcard__label">${max ? '已满级' : '升级'}</span>
      </div>
      <div class="shopbar__cards">${slots.map((slot, idx) => {
        if (!slot) return html`<${EmptyCard} key=${idx} />`;
        if (!slot.id) return html`<div class="scard"><span>棋子 #${slot.type}</span></div>`;
        const Card = slot.kind === 'item' ? ItemCard : ChessCard;
        const inspect = () => onInspect({ kind: slot.kind, id: slot.id, slot: idx });
        return html`<${Card} key=${idx} idx=${idx} slot=${slot} priv=${priv} still=${true}
          free=${slot.price === 0} onTap=${inspect} onDetail=${inspect} />`;
      })}</div>
      <div class="funds"><div class="funds__hex"><b class="funds__num num">${money}</b></div><span class="funds__label">目前资金</span></div>
    </div>
  </section>`;
}

function matchingStages(game, chess, stages) {
  const byType = new Map(Object.values(chess).map(rec => [rec.identifier, rec]));
  const cells = new Map();
  function collect(state) {
    for (const piece of state?.pieces || []) {
      const [row, col] = piece.pos || [], rec = byType.get(piece.type);
      if (!rec || !(row >= 2 && row <= 5 && col >= 2 && col <= 10)) continue;
      const key = [row + 7, col].join(',');
      // A custom lineup slot can stand for a different operator.
      const groundOnly = !rec.isDiy && rec.position === 'MELEE' && !meleeOnHighGround(rec);
      cells.set(key, cells.get(key) || groundOnly);
    }
  }
  const bossStart = game.opening?.mode === 'mode_single_funny' ||
    game.frames.some(f => f.round === 9 && f.report?.boss) ? 9 : 14;
  for (const frame of game.frames) if (frame.round >= 1 && frame.round < bossStart) collect(frame.state);
  for (const checkpoint of game.checkpoints || []) {
    const round = game.frames[checkpoint.frame]?.round;
    if (round >= 1 && round < bossStart) Object.values(checkpoint.peers || {}).forEach(collect);
  }
  return stages.filter(stage => {
    const { melee, rangedOnly, changedByDevices } = stage.deployTiles.normal;
    const ground = new Set([...melee, ...changedByDevices].map(String));
    const high = new Set(rangedOnly.map(String));
    return [...cells].every(([key, groundOnly]) => ground.has(key) || (!groundOnly && high.has(key)));
  });
}

async function start() {
  const files = ['config', 'chess', 'items', 'stages', 'bonds', 'backups', 'enemies', 'bosses', 'effects', 'bands', 'garrisons', 'factions', 'choices'];
  let [game, assets, local, extraSkills, ...tables] = await Promise.all([
    read('/record.json'), read('/portraits.json'), read('/data/local-assets.json'),
    read('/extra-skills.json'),
    ...files.map(f => read(`/season/${f}.json`))
  ]);
  const values = Object.fromEntries(files.map((key, i) => [key, tables[i]]));
  if (game.coverage?.length) {
    const note = el('coverage-note');
    const ranges = game.coverage.filter(s => s.from).map(s => s.from === s.to ? 'R' + s.from : 'R' + s.from + '–R' + s.to);
    note.textContent = '记录范围　' + ranges.join('、') + (game.coverage.at(-1).terminal ? ' · 已结算' : ' · 截至导出位置');
    note.hidden = false;
  }
  for (const [id, item] of Object.entries(values.items)) {
    if (item.goldenId === id && item.baseId !== id && !item.name.includes('进阶')) {
      item.name += '（进阶）';
    }
  }
  let stage = values.stages[game.stage], stageSource = '';
  if (!stage) {
    const maps = Object.values(values.stages).filter(s => /^act3autochess_m\d\d$/.test(s.id) && s.deployTiles?.normal);
    const matches = matchingStages(game, values.chess, maps);
    const query = new URLSearchParams(location.search);
    const manual = maps.find(s => s.id === query.get('map'));
    stage = manual || matches[0];
    stageSource = manual ? '手动预览' : matches.length === 1 ? '按站位推定' : '地图未记录 · 示意';
    const picker = el('map-preview');
    picker.hidden = false;
    picker.add(new Option('更换预览地图…', ''));
    for (const s of maps) picker.add(new Option(s.name, s.id));
    picker.value = manual?.id || '';
    picker.disabled = true;
    if (stage && assets.canLoadBoardAssets) {
      el('status').textContent = '正在载入' + stage.name + '的棋盘素材…';
      // Already-open replay services can still draw from their existing local cache.
      try {
        const bundle = await read('/board-assets/' + stage.id + '.json');
        assets = bundle.assets;
        local = bundle.local;
      } catch (err) {
        console.warn('使用已有棋盘素材', err);
      }
    }
  }
  const defs = new Map();
  function selectedSkill(pick, record) {
    if (!Number.isInteger(pick?.skillIndex)) return null;
    const level = record.status.skillLevel;
    const matches = s => s?.index === pick.skillIndex && s.level === level;
    if (pick.charId === record.charId) {
      const own = record.skills?.find(matches) || (matches(record.skill) && record.skill);
      if (own) return own;
    }
    const form = unitForm(values.backups, pick.charId, record.status);
    const skill = form?.skills?.find(matches) || extraSkills[pick.charId]?.[level]?.find(matches);
    if (skill) return skill;
    for (const native of Object.values(values.chess)) {
      if (native.charId !== pick.charId) continue;
      const candidate = native.skills?.find(matches);
      if (candidate) return candidate;
    }
    return null;
  }
  function loadLineup(player) {
    const picks = player?.extraLineup;
    const chess = { ...values.chess };
    for (const [id, record] of Object.entries(chess)) {
      const pick = record.isDiy ? picks?.[record.baseId] : player?.operatorLoadouts?.[record.baseId];
      const substitute = pick && record.charId !== pick.charId && record.backup?.charId === pick.charId
        ? standInRecord(record, values.backups) : null;
      const base = substitute || record;
      const skill = selectedSkill(pick, base);
      const name = pick?.name || (pick && pick.charId !== base.charId && values.backups.units?.[pick.charId]?.name);
      chess[id] = { ...base, charId: pick?.charId ?? base.charId, name: name || base.name,
        skill, skills: skill ? [{ ...skill, isDefault: true }] : [],
        assets: { ...base.assets, ...(pick && pick.charId !== base.charId
          ? { avatar: pick.charId, portrait: pick.charId, spine: pick.charId } : {}), skillIcon: skill?.iconId ?? null } };
    }
    data.setContent({ id: game.version, values: { ...values, chess, assets, local } });
    defs.clear();
    for (const [kind, table] of [['chess', chess], ['item', values.items]]) {
      for (const [id, record] of Object.entries(table)) {
        if (Number.isInteger(record.identifier)) defs.set(record.identifier, { ...record, id, kind });
      }
    }
    const entries = Object.entries(picks || {}).sort(([a], [b]) => a.localeCompare(b));
    render(entries.length ? entries.map(([id, pick]) => {
      const skill = chess[id]?.skill;
      const description = Number.isInteger(pick.skillIndex)
        ? `S${pick.skillIndex + 1} · ${skill?.name || '技能名称未收录'}` : '技能未记录';
      const avatar = chessAvatarUrl(assets, {charId: pick.charId});
      const name = pick.name || pick.charId;
      const slot = id.match(/^chess_char_(\d+)_diy(\d+)_a$/);
      return html`<div class="extra-pick" key=${id}>
        ${avatar ? html`<img src=${avatar} alt="" />` : html`<span class="extra-avatar-empty" aria-hidden="true">?</span>`}
        <div><strong>${name}</strong><small>${slot ? slot[1]+' 费 · '+slot[2]+' 号位' : id}</small>
          <small>${description}</small></div></div>`;
    })
      : (picks ? '未记录额外干员' : '缺少开局编队记录'), el('extra-picks'));
  }
  const label = id => {
    const rec = defs.get(id);
    return rec ? rec.name + (rec.kind === 'chess' && rec.isGolden ? '（精锐）' : '') : `#${id}`;
  };
  const players = (game.players || []).map(p => ({
    ...p, playerId: String(p.seat), seat: p.seat - 1, alive: p.lp > 0
  }));
  const myId = String(game.seat);
  loadLineup(players.find(p => p.playerId === myId));
  const checkpoints = game.checkpoints || [];
  const reports = new Map(game.frames.filter(f => f.report).map(f => [f.round, f.report]));
  const dialog = el('battle-report');
  const infoDialog = el('opening-info');
  function showReportBonds(show) {
    dialog.classList.toggle('show-bonds', show);
    el('report-switch').textContent = show ? '返回战报' : '盟约变化';
    el('report-switch').setAttribute('aria-expanded', String(show));
    el('report-body').scrollTop = 0;
  }
  el('report-switch').onclick = () => showReportBonds(!dialog.classList.contains('show-bonds'));
  function openInfo() {
    stop();
    render(html`<${OpeningBriefing} info=${game.opening} values=${values} assets=${assets} stage=${stage} local=${local} />`, el('opening-content'));
    infoDialog.showModal();
  }
  el('opening-close').onclick = () => infoDialog.close();
  let watchedId = myId, frames = game.frames;
  let steps = [];
  let homeIndex = 0, homeScroll = 0;
  const bondByName = new Map(Object.values(values.bonds).map(bond => [bond.name, bond]));
  const host = el('board');
  let view;
  if (stage && local.groups['map/autochess']?.TX_autochessi_D) {
    try {
      const { createFieldView } = await import('/js/render/app.js');
      const fieldAssets = createAssets({ manifest: assets, localManifest: local });
      view = await createFieldView(host, { data, assets: fieldAssets, board: '3d',
        padding: hudPadding, hud: hudBands, settings: { quality: 'high', officialFx: 'off' } });
    } catch (err) {
      console.warn('棋盘渲染器初始化失败', err);
    }
  }
  if (!view) view = createFallbackView(host, { data, assets });
  view.setStage(stage);
  view.setCamera('prep', { instant: true, shop: true });
  let index = 0, timer = null;
  function enemyCounts(counts, empty) {
    if (counts == null) return '未记录';
    const rows = Object.entries(counts);
    return rows.length ? rows.map(([name, n]) => html`<div key=${name}>${name} ×${n}</div>`) : empty;
  }
  function openReport() {
    const round = frames[index].round, report = reports.get(round);
    if (!report) return;
    stop();
    const ordered = [...players].sort((a, b) =>
      Number(b.playerId === watchedId) - Number(a.playerId === watchedId) || a.seat - b.seat);
    el('report-title').textContent = `第 ${round} 回合 · ${report.boss ? '首领战回顾' : '作战记录'}`;
    render(report.boss ? html`<${BossRoundReview} report=${report} watchedId=${watchedId} myId=${myId}
      playerName=${ordered[0]?.name || watchedId + ' 号位'} />` : ordered.map(p => {
      const row = report.players[p.playerId];
      if (!row) return null;
      const out = row.before === 0;
      const lost = row.after == null ? null : Math.max(0, row.before - row.after);
      const escaped = Object.keys(row.escaped || {}).length > 0;
      const duplicate = players.some(other => other !== p && other.name === p.name);
      return html`<section key=${p.playerId} class="report-player">
        <h3>${p.name}${duplicate ? `（${p.seat + 1} 号位）` : ''}${p.playerId === myId ? '（我）' : ''}</h3>
        <dl><div><dt>漏怪</dt><dd>${out ? '已淘汰' : enemyCounts(row.leaks, '无漏怪')}</dd></div>
        <div><dt>联防消灭</dt><dd>${out ? '不适用' : report.relay
          ? enemyCounts(row.eliminated, '无') : '未记录联防'}</dd></div>
        <div><dt>扣血</dt><dd class=${lost ? 'report-loss' : ''}>${lost == null ? '未记录结算' : lost
          ? `−${lost}（${row.before} → ${row.after}）` : out ? '—' : '无损'}</dd>
          ${escaped && html`<dd class="report-escaped">通过联防${enemyCounts(row.escaped, '')}</dd>`}</div></dl>
      </section>`;
    }), el('report-players'));
    const panel = el('report-bonds');
    panel.hidden = report.boss && watchedId !== myId;
    el('report-switch').hidden = panel.hidden;
    showReportBonds(false);
    render(panel.hidden ? null : html`<${BondChanges} row=${report.players[watchedId]}
      playerName=${ordered[0]?.name || watchedId + ' 号位'} />`, panel);
    el('report-continue').hidden = watchedId !== myId || nextRoundStart() === undefined;
    if (!dialog.open) dialog.showModal();
  }
  let pen = false;
  let selected = null, detailContext = null;
  function paintDetail() {
    if (!detailContext) return;
    const { pieces, priv, bonds, slots } = detailContext;
    if (selected?.slot != null && slots[selected.slot]?.id !== selected.id) selected = null;
    const detail = resolveDetail(selected, pieces, { priv });
    if (!detail) selected = null;
    render(detail && html`<${DetailPanel} key=${selected.uid ?? selected.id} detail=${detail}
      bonds=${bonds} editable=${false} onClose=${() => inspect(null)} />`, el('inspection'));
    const chips = el('inspection').querySelector('.dhead__chips');
    if (chips) {
      const label = marks.get(detail?.piece?.uid)?.facing;
      if (label) chips.dataset.facing = '朝向' + label;
      else delete chips.dataset.facing;
    }
  }
  function inspect(target) {
    if (target) stop();
    selected = target;
    paintDetail();
  }
  view.on('pieceClick', e => {
    if (e.enemyKey) inspect({ kind: 'enemy', id: e.enemyKey });
    else if (Number.isInteger(e.uid)) inspect({ kind: 'piece', uid: e.uid });
  });
  view.on('tileClick', () => inspect(null));
  function togglePen(on) {
    pen = on;
    selected = null;
    view.setCamera(on ? 'pen' : 'prep', { shop: !on });
    show(index);
  }
  let marks = new Map();
  view.on('pieceHover', ({ uid }) => { host.title = marks.get(uid)?.detail || ''; });
  function decorate() {
    const board = host.querySelector('.ff-board');
    if (!board) return;
    for (const piece of board.querySelectorAll('[data-uid]')) {
      const mark = marks.get(Number(piece.dataset.uid));
      if (!mark) continue;
      piece.dataset.name = mark.short;
      piece.title = mark.detail;
      piece.toggleAttribute('data-facing', !!mark.facing);
      piece.classList.toggle('changed', mark.changed);
    }
  }
  if (view.kind === 'fallback') {
    new MutationObserver(decorate).observe(host, { childList: true, subtree: true });
    new ResizeObserver(() => requestAnimationFrame(decorate)).observe(host);
  }
  function show(i) {
    if (frames[index]?.round !== frames[i].round) selected = null;
    index = i;
    const frame = frames[i];
    const state = frame.state || { pieces: [], slots: [] };
    const team = players.map(p => {
      const lp = frame.hp?.[p.playerId] ?? (frame.hp ? null : p.lp);
      return { ...p, lp, alive: lp == null || lp > 0 };
    });
    const self = team.find(p => p.playerId === watchedId);
    const selectionPanel = el('selection-result');
    selectionPanel.hidden = !frame.selection;
    el('hud').inert = !!frame.selection;
    el('inspection').inert = !!frame.selection;
    render(frame.selection ? html`<${SelectionResult} key=${i} frame=${frame} team=${team} myId=${myId}
      enemies=${values.enemies} hasNext=${i < steps.at(-1)} onNext=${() => go(adjacent(true))} />` : null, selectionPanel);
    const round = frame.round ?? game.round;
    const deadline = game.deadlines?.[round] ?? game.phaseEnd;
    const pub = { players: team, round, phase: 'PREP', deadline: deadline != null ? deadline * 1000 : null };
    const prior = new Map((frames[i - 1]?.state?.pieces || []).map(p => [p.uid, p]));
    const peer = watchedId !== myId;
    if (!state.enemies && pen) {
      pen = false;
      view.setCamera('prep', { shop: true, instant: true });
    }
    host.style.visibility = frame.state ? '' : 'hidden';
    el('snapshot-note').textContent = frame.checkpoint ? '休整结束时的阵容与血量' : '';
    if (!frame.state) el('snapshot-note').textContent = '该玩家在这个检查点缺少完整阵容记录。';
    if (frame.selection) el('snapshot-note').textContent = '';
    if (frame.viewSeat && !peer && !frame.checkpoint && !frame.report) {
      const source = players.find(p => p.playerId === String(frame.viewSeat));
      el('snapshot-note').textContent = `录制时观战：${source?.name || frame.viewSeat + ' 号位'} · ${frame.state ? '棋盘显示本人阵容' : '缺少本人阵容记录'}`;
    }
    if (frame.report && frame.state) el('snapshot-note').textContent = '棋盘显示本轮战前阵容';
    el('peer-report').hidden = !peer || !reports.has(round);
    const enemies = state.enemies;
    const priv = { board: [], hand: [], temp: [], nextEnemies: (enemies || []).map(enemy => {
      const rec = values.enemies[enemy.enemyKey];
      return { ...enemy, elite: rec?.rank === 'ELITE', boss: rec?.rank === 'BOSS',
        fly: rec?.stats?.motion === 'FLY' };
    }) };
    const unknown = [], pieces = new Map();
    marks = new Map();
    for (const p of state.pieces) {
      const def = defs.get(p.type);
      if (!def) { unknown.push(label(p.type)); continue; }
      pieces.set(p.uid, { uid: p.uid, id: def.id, kind: def.kind, golden: def.isGolden, items: [] });
    }
    for (const p of state.pieces) {
      if (p.owner != null && pieces.has(p.owner) && pieces.has(p.uid)) pieces.get(p.owner).items.push(pieces.get(p.uid));
    }
    for (const p of state.pieces) {
      const piece = pieces.get(p.uid);
      if (!piece || p.owner != null) continue;
      const [row, col, facing] = p.pos || [];
      let direction;
      if (row >= 2 && row <= 5 && col >= 2 && col <= 10) {
        if (piece.kind === 'chess' && Number.isInteger(facing)) direction = facings[facing];
        if (direction) piece.dir = direction.dir;
        priv.board.push({ ...piece, row: row + 7, col });
      } else if ((row === 0 && col === 0) || (row === -1 && col < 0)) {
        const idx = -col;
        const rack = piece.kind === 'item' ? priv.temp : priv.hand;
        if (idx < (piece.kind === 'item' ? 5 : 10) && !rack[idx]) rack[idx] = piece;
        else unknown.push(label(p.type));
      } else unknown.push(label(p.type));
      const old = prior.get(p.uid);
      const equipped = state.pieces.filter(it => it.owner === p.uid).map(it => label(it.type));
      const details = [label(p.type), ...equipped];
      if (direction) details.push('朝向' + direction.label);
      marks.set(p.uid, { short: defs.get(p.type).name, detail: details.join(' · '), facing: direction?.label,
        changed: !peer && !frame.checkpoint && i > 0 && (!old || old.type !== p.type || String(old.pos) !== String(p.pos)) });
    }
    view.setPrep(priv, { editable: false });
    if (view.kind === 'fallback') requestAnimationFrame(decorate);
    else {
      const cells = [];
      for (const p of priv.board) if (marks.get(p.uid)?.changed) cells.push([p.row, p.col]);
      for (const [idx, p] of priv.hand.entries()) if (p && marks.get(p.uid)?.changed) cells.push([7, idx]);
      for (const [idx, p] of priv.temp.entries()) if (p && marks.get(p.uid)?.changed) cells.push([8, 4 + idx]);
      view.highlightTiles(cells, { group: 'replay', color: 0xffcc65, fill: 0.18, line: 0.9 });
    }
    el('unplaced').textContent = unknown.length ? '位置未确认　' + unknown.join('、') : '';
    const slots = state.slots.map(slot => {
      if (!slot) return null;
      const def = defs.get(slot.type);
      return def ? { kind: def.kind, id: def.id, price: slot.price } : slot;
    });
    Object.assign(priv, { playerId: watchedId, lp: self?.lp, funds: state.money });
    const bonds = [];
    for (const [name, [active, layers, count]] of Object.entries(state.bonds || {})) {
      const def = bondByName.get(name);
      if (!def) continue;
      const tier = active ? Math.max(1, def.thresholds.filter(n => n <= count).length) : 0;
      bonds.push({ bondId: def.bondId, active, layers, count, tier });
    }
    detailContext = { pieces: new Map([...pieces].map(([uid, piece]) => [uid, { piece }])), priv, bonds, slots };
    paintDetail();
    render(html`<${TopBar} pub=${pub} priv=${priv} held=${true} config=${values.config} onDrawer=${openInfo}
        onExit=${exitReplay}
        frozenAt=${frame.timestamp != null ? frame.timestamp * 1000 : null} pen=${pen}
        penAvail=${Array.isArray(enemies)} onPen=${togglePen} />
      ${!pen && state.bonds && html`<div class="gm__bonds"><${BondStrip} bonds=${bonds} /></div>`}
      <${TeamPanel} pub=${pub} myId=${myId} watching=${peer ? `n:${watchedId}` : null} onWatch=${p => switchPlayer(p.playerId)} />
      ${!pen && frame.state && html`<${ReplayShop} priv=${priv} state=${state} slots=${slots} deployCap=${values.config.economy?.deployCap} onInspect=${inspect} />
        <${ReplayBand} band=${values.bands[self?.bandId]} state=${state} events=${frame.bandEvents} effects=${values.effects} />`}
      <section class="enemy-preview" aria-label="本轮敌人">
        <button type="button" class="enemy-summary" onClick=${() => togglePen(!pen)}
            aria-expanded=${pen} disabled=${!pen && !enemies}>
          ${pen ? '返回棋盘' : '本轮敌人'}　${enemies ? enemies.reduce((sum, e) => sum + e.count, 0) + ' 只' : '未记录'}
        </button>
        ${pen && enemies?.length > 0 && html`<ul>${enemies.map(e => html`
          <li class=${e.reward ? 'reward' : ''}>
            ${assets.enemies?.[e.enemyKey]?.icon && html`<img src=${assets.enemies[e.enemyKey].icon} alt="" />`}
            <span>${e.name}${e.reward ? '（奖励怪）' : ''}</span><b>×${e.count}</b>
          </li>`)}</ul>`}
      </section>`, el('hud'));
    for (const control of el('hud').querySelectorAll('button, [tabindex]')) {
      if (control.matches('.gtop__exit')) {
        control.inert = false;
        control.title = window.MobileObserver ? '返回观察台' : '关闭运营回放';
        control.setAttribute('aria-label', control.title);
        continue;
      }
      control.inert = !((checkpoints.length && control.matches('.team__btn')) || control.matches('.scard, .enemy-summary, [data-testid="check-enemy"]') ||
        control.matches('[data-testid="check-player"]'));
    }
    const clock = el('hud').querySelector('.countdown');
    if (clock) {
      clock.hidden = pub.deadline == null || frame.timestamp == null;
      const caption = clock.querySelector('.countdown__label');
      if (caption) caption.textContent = '距开战';
    }
    if (!peer && checkpoints.length) el('jump').value = frame.checkpoint ? String(nearestCheckpoint(i)) : '';
    const step = steps.findIndex(n => n >= i);
    const onStep = steps[step] === i;
    el('count').textContent = onStep ? `${step + 1} / ${steps.length}` : '战前检查点';
    el('seek').value = step;
    el('prev').disabled = i <= steps[0];
    el('next').disabled = i >= steps.at(-1);
    const buttons = el('timeline').children;
    for (const b of buttons) {
      b.classList.toggle('active', onStep && b === buttons[step]);
      if (onStep && b === buttons[step]) b.setAttribute('aria-current', 'step');
      else b.removeAttribute('aria-current');
    }
    const nav = el('timeline'), active = buttons[step];
    const top = active.getBoundingClientRect().top - nav.getBoundingClientRect().top;
    if (top < 0 || top + active.offsetHeight > nav.clientHeight)
      nav.scrollTop += top - nav.clientHeight / 2 + active.offsetHeight / 2;
  }
  function stop() { clearInterval(timer); timer = null; el('play').textContent = '播放'; }
  function visit(i) {
    show(i);
    if (frames[i].report) openReport();
  }
  function go(i) { if (i !== undefined) { stop(); visit(i); } }
  function adjacent(forward) {
    return forward ? steps.find(i => i > index) : steps.findLast(i => i < index);
  }
  function nextRoundStart() {
    return steps.find(i => i > index && frames[i].round > frames[index].round);
  }
  function play() {
    if (timer) { stop(); return; }
    if (index === steps.at(-1)) {
      visit(steps[0]);
      if (dialog.open) return;
    }
    el('play').textContent = '暂停';
    timer = setInterval(() => {
      const next = adjacent(true);
      if (next !== undefined) visit(next);
      if (index === steps.at(-1)) stop();
    }, 1400);
  }
  const mode = view.kind === 'fallback' ? '简图' : view.stats().board3d?.on ? '3D 棋盘' : '2D 棋盘';
  el('stage').textContent = [stage?.name || '地图未记录', stage && stageSource, mode].filter(Boolean).join(' · ');

  function nearestCheckpoint(frameIndex) {
    return Math.max(0, checkpoints.findLastIndex(c => c.frame <= frameIndex));
  }
  function checkpointLabel(frame) {
    return `第 ${frame.round} 回合 · 休整结束`;
  }
  function buildList() {
    const list = el('timeline');
    list.replaceChildren();
    steps = [];
    for (const [i, frame] of frames.entries()) {
      // On the home timeline the report follows the last operation directly.
      // The jump menu still opens the original pre-battle snapshot.
      if (watchedId === myId && frame.checkpoint && frames[i + 1]?.report && frames[i + 1].round === frame.round) continue;
      steps.push(i);
      const button = document.createElement('button'), time = document.createElement('time');
      time.textContent = frame.time;
      const actions = frame.checkpoint
        ? [checkpointLabel(frame), ...frame.actions.slice(1)] : frame.actions;
      button.classList.toggle('checkpoint', !!frame.checkpoint);
      button.classList.toggle('report', !!frame.report);
      button.classList.toggle('selection', !!frame.selection);
      button.append(time, document.createTextNode(actions.map(actionLabel).join('　／　')));
      button.onclick = () => go(i);
      list.append(button);
    }
    el('seek').max = steps.length - 1;
  }
  function switchPlayer(id) {
    if (!checkpoints.length || id === watchedId) return;
    stop();
    const wasHome = watchedId === myId, home = id === myId;
    if (wasHome) {
      homeIndex = index;
      homeScroll = el('timeline').scrollTop;
    }
    const dest = home ? homeIndex : wasHome ? nearestCheckpoint(index) : index;
    watchedId = id;
    loadLineup(players.find(p => p.playerId === id));
    frames = home ? game.frames : checkpoints.map(c => ({
      ...game.frames[c.frame], state: c.peers[id] || null, bandEvents: [],
      actions: [game.frames[c.frame].actions[0]]
    }));
    selected = null;
    pen = false;
    view.setCamera('prep', { shop: true, instant: true });
    el('history-title').textContent = home ? '操作时间线' : players.find(p => p.playerId === id).name + ' · 检查点';
    el('jump').hidden = !home;
    el('return-self').hidden = home;
    el('play').hidden = !home;
    buildList();
    show(dest);
    if (home) el('timeline').scrollTop = homeScroll;
  }
  const prompt = new Option('跳到回合检查点…', '');
  prompt.disabled = true;
  el('jump').add(prompt);
  for (const [i, c] of checkpoints.entries()) {
    el('jump').add(new Option(checkpointLabel(game.frames[c.frame]), String(i)));
  }
  el('jump').hidden = !checkpoints.length;
  el('jump').onchange = () => go(checkpoints[Number(el('jump').value)].frame);
  el('return-self').onclick = () => switchPlayer(myId);
  el('peer-report').onclick = openReport;
  el('report-close').onclick = () => dialog.close();
  el('report-continue').onclick = () => {
    const next = nextRoundStart();
    dialog.close();
    if (next === undefined) return;
    visit(next);
    if (!dialog.open && next < steps.at(-1)) play();
  };
  buildList();
  const mapPicker = el('map-preview');
  if (!mapPicker.hidden) {
    mapPicker.disabled = false;
    mapPicker.onchange = () => {
      const url = new URL(location.href);
      if (mapPicker.value) url.searchParams.set('map', mapPicker.value);
      else url.searchParams.delete('map');
      const stamp = game.frames[watchedId === myId ? index : homeIndex]?.timestamp;
      if (stamp != null) url.searchParams.set('at', stamp);
      location.replace(url);
    };
  }
  el('prev').onclick = () => go(adjacent(false));
  el('next').onclick = () => go(adjacent(true));
  el('play').onclick = play;
  el('seek').oninput = e => go(steps[Number(e.target.value)]);
  document.addEventListener('keydown', e => {
    if (dialog.open || infoDialog.open || e.target.matches('select, input')) return;
    if (e.key === 'Escape' && selected) { inspect(null); return; }
    if (e.key === 'Escape' && pen) { togglePen(false); return; }
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      e.preventDefault(); go(adjacent(e.key === 'ArrowRight'));
    }
  });
  const query = new URLSearchParams(location.search);
  const at = query.get('at'), round = Number(query.get('round'));
  const requestedStep = steps.find(i => String(game.frames[i].timestamp) === at);
  const roundStart = steps.find(i => game.frames[i].round === round);
  if (requestedStep !== undefined) visit(requestedStep);
  else if (roundStart !== undefined) visit(roundStart);
  else show(checkpoints.find(c => game.frames[c.frame].round === game.round)?.frame ?? 0);
  el('status').textContent = round && roundStart === undefined ? `未记录第 ${round} 回合的棋盘帧` : '';
  if (new URLSearchParams(location.search).get('info') === '1' && !dialog.open) openInfo();
}
start().catch(err => { el('status').textContent = `回放加载失败：${err.message}`; console.error(err); });

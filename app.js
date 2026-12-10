const $ = id => document.getElementById(id);
let token, previewTimer, currentContext, currentSnapshot, audiencePoll, campaignVersion='', submitting=false;
const format = value => new Intl.NumberFormat('en-US').format(value);
function selectedAudiences(){return [...document.querySelectorAll('[name=audience]:checked')].map(x=>x.value).sort();}
function payload() { return {name:$('name').value,text:$('message').value,audiences:selectedAudiences(),snapshot_id:currentSnapshot?.id,budget_usd:$('budget').value,recipient_limit:$('recipient-limit').value,pilot_limit:$('pilot-limit').value,start_central:$('start-central').value,segment_allowance_usd:$('cost-allowance').value}; }
async function api(path, body) {
  const response = await fetch(path, body ? {method:'POST',headers:{'Content-Type':'application/json','X-Campaign-Session':token},body:JSON.stringify(body)} : {});
  const result = await response.json(); if(!response.ok) throw new Error(result.error || 'Request failed.'); return result;
}
function feedback(message, error=false){ $('feedback').textContent=message; $('feedback').classList.toggle('error',error); }
function node(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;}
function renderConnection(value){
  const connected=value.status.startsWith('Connected');
  $('connection-title').textContent=currentContext?.mode==='demo'?'Offline demo · fictional audience.':connected?(currentContext?.sending_enabled?'Bird connected · ready for your broadcast approval.':'Bird connected · sending is disabled.'):'Bird connection has not been verified.';
  $('connection-detail').textContent=connected?`${value.audiences} audiences · ${value.active_sender_suppressions} active sender blocks · Last checked ${new Date(value.checked_at).toLocaleString()}.`:'You can preview and save drafts here. No customer messages can be sent.';
}
function renderReadiness(campaigns){
  if(!currentContext)return;
  const count=campaigns.reduce((n,c)=>n+(c.sandbox_test?0:c.send_count),0);
  $('api-readiness').textContent=currentContext.mode==='demo'?'Use the sample contacts to draft a campaign, review eligibility and estimate costs. Sending is disabled.':currentContext.readiness.api_test_passed?`API integration test passed · ${currentContext.readiness.test_messages} simulated messages · all expected outcomes matched · $${Number(currentContext.readiness.observed_test_cost_usd).toFixed(4)} observed test charges. Customer submissions in displayed campaigns: ${format(count)}.`:'API integration test not yet complete.';
}
function renderSnapshot(value){
  if(!value || JSON.stringify([...value.audiences].sort())!==JSON.stringify(selectedAudiences())){
    currentSnapshot=null;$('use-all').disabled=true;$('audience-result').textContent='Run the live check for this selection.';$('live-eligible').textContent='Not checked';$('consent-review').textContent='Not checked';return;
  }
  currentSnapshot=value;const c=value.counts;
  $('use-all').disabled=false;
  $('live-eligible').textContent=format(c.us_not_blocked||0);$('consent-review').textContent=format(c.consent_review_required||0);
  $('audience-result').textContent=`Checked ${new Date(value.created_at).toLocaleString()}: ${format(value.source_members)} Bird members; ${format(c.us_not_blocked||0)} usable U.S. numbers without active Bird opt-outs; ${format(c.consent_review_required||0)} consent-history review flags. Excluded: ${format(c.active_opt_out||0)} blocked, ${format(c.outside_us||0)} outside the U.S., ${format((c.invalid||0)+(c.non_mobile_numbering_type||0))} invalid or service-number types. No subscription preferences were changed.`;
}
async function preview(){
  $('bubble').textContent=$('message').value || 'Your message will appear here.';
  try{
    const plan=await api('/api/preview',payload());
    $('records').textContent=format(plan.source_records);$('unique').textContent=format(plan.unique_formatted_numbers);
    $('chars').textContent=format(plan.sms.characters)+' characters';$('encoding').textContent=plan.sms.encoding+' · '+plan.sms.segments+' segment'+(plan.sms.segments===1?'':'s');$('segments').textContent=plan.sms.segments;
    $('issues').textContent=plan.draft_issues.join(' ') + (plan.review_groups_selected?' Selected review groups need status reconciliation before release.':'');
  }catch(e){$('issues').textContent=e.message;}
}
function renderDrafts(drafts){
  $('drafts').replaceChildren();
  if(!drafts.length){$('drafts').textContent='No drafts yet.';return;}
  for(const draft of drafts){const row=node('div',undefined,'draft'),details=node('div');details.append(node('strong',draft.name),node('small',new Date(draft.created_at).toLocaleString()+' · '+draft.plan.sms.segments+' segment'+(draft.plan.sms.segments===1?'':'s')+' per message · Draft only'));
    const open=node('button','Open');open.addEventListener('click',()=>{$('name').value=draft.name;$('message').value=draft.plan.text;for(const check of document.querySelectorAll('[name=audience]'))check.checked=draft.plan.audiences.includes(check.value);renderSnapshot(currentContext.last_preflight);preview();feedback('Draft opened. No campaign is scheduled.');});row.append(details,open);$('drafts').append(row);}
}
function checkRow(text){const label=node('label',undefined,'release-check');const check=node('input');check.type='checkbox';label.append(check,node('span',text));return {label,check};}
async function campaignAction(c,action,body={}){if(submitting)return;submitting=true;try{await api(`/api/campaigns/${c.id}/${action}`,body);renderCampaigns(await api('/api/campaigns'));feedback(action==='approve'?'Broadcast queued. Watch the pilot in Campaigns & delivery.':'Campaign updated.');}catch(e){feedback(e.message,true);}finally{submitting=false;}}
function renderCampaigns(campaigns){
  renderReadiness(campaigns);
  const version=JSON.stringify(campaigns);if(version===campaignVersion)return;campaignVersion=version;
  const view=new Map([...document.querySelectorAll('.campaign-card')].map(card=>[card.dataset.id,{digest:card.dataset.digest,open:card.querySelector('details')?.open,checks:[...card.querySelectorAll('input[type=checkbox]')].map(x=>x.checked),confirmation:card.querySelector('input[type=text]')?.value||''}]));
  $('campaigns').replaceChildren();if(!campaigns.length){$('campaigns').textContent='No launch reviews yet.';return;}
  for(const c of campaigns){
    const card=node('div',undefined,'campaign-card'),top=node('div',undefined,'section-top');card.dataset.id=c.id;card.dataset.digest=c.review_digest;top.append(node('h3',c.name),node('span',c.state.replaceAll('_',' ')));card.append(top);
    const counts=c.counts,failed=['failed','undelivered','expired','rejected'].reduce((n,k)=>n+(counts[k]||0),0);
    card.append(node('p',`${format(c.selected_recipients)} reviewed recipients · ${format(c.send_count)} submitted · ${format(counts.delivered||0)} delivered · ${format(failed)} failed`,'campaign-metrics'));
    card.append(node('p',`Observed charges: $${Number(c.observed_cost_usd).toFixed(4)} · Reserved allowance: $${Number(c.reserved_usd).toFixed(2)} · Reviewed budget allowance: $${Number(c.options.budget_usd).toFixed(2)}`,'hint'));
    card.append(node('p',`Planning allowance for all ${format(c.selected_recipients)} selected recipients: $${Number(c.planned_cost_allowance_usd).toFixed(2)}. ${c.budget_covers_selected?'Your budget covers the full selected group at that allowance.':'Your budget covers only part of this group.'}`,'hint'));
    card.append(node('p',c.notice,'campaign-notice'));
    if(c.defer_delivery_review)card.append(node('p','Delivery results will be reviewed after sending.','hint'));
    if(c.faster_batches)card.append(node('p','Fast sending enabled. The next batch starts as soon as pricing and Bird rate limits allow.','hint'));
    const detail=node('details'),summary=node('summary','Review message and launch limits');detail.append(summary,node('p',c.text,'review-message'));
    const window=c.options.extra_send_until?'Early sending until '+new Date(c.options.extra_send_until).toLocaleString('en-US',{timeZone:'America/Chicago'})+' Central. Held recipients: Monday from 2 p.m. Central.':'Customer-send window: 2–5 p.m. Central.';
    detail.append(node('p',`Start: ${new Date(c.options.start_at).toLocaleString('en-US',{timeZone:'America/Chicago'})} Central. ${window} Pilot: ${c.options.pilot_limit}. Maximum: ${c.options.recipient_limit} recipients. ${c.segments} segment(s) per message. Cost allowance: $${c.options.segment_allowance_usd} per segment. Unsubmitted work expires ${new Date(c.options.stop_at).toLocaleString('en-US',{timeZone:'America/Chicago'})} Central.`,'hint'));
    if(c.sandbox_test){detail.append(node('p','Controlled API simulations only: +15005550006 (delivery), +15005550002 (unreachable) and +15005550009 (opt-out). Bird synthesizes the results; no carrier or real phone is contacted. Normal per-segment charges apply. This test has its own approval and never enables customer sending.','hint'));}
    if(c.state==='ready'&&!c.sandbox_test){
      const permission=checkRow('I confirm current SMS marketing permission for the reviewed recipients.'),message=checkRow('I approve this exact message and timing.'),cost=checkRow('I approve real paid SMS charges using this budget and cost allowance; actual Bird fees can vary.'),wallet=checkRow('I have sufficient Bird credit to fund this broadcast.');detail.append(permission.label,message.label,cost.label,wallet.label);
      if(currentContext.mode!=='demo'&&currentContext.bird_organization){const funding=node('a','Check or add Bird credit');funding.href=`https://bird.com/dashboard/o/${encodeURIComponent(currentContext.bird_organization)}/billing/overview`;funding.target='_blank';funding.rel='noopener noreferrer';funding.className='funding-link';detail.append(funding);}
      let history;if(c.consent_review_required){history=checkRow(`I reviewed the ${format(c.consent_review_required)} flagged source-history records and confirmed newer opt-in permission.`);detail.append(history.label);}
      let partial;if(!c.budget_covers_selected){partial=checkRow('I approve a partial broadcast that stops when the planning allowance is used.');detail.append(partial.label);}
      const input=node('input');input.type='text';input.placeholder='Type SEND to confirm';input.setAttribute('aria-label','Type SEND to confirm release');detail.append(input);
      const send=node('button',c.live_sending_enabled?'Approve & queue broadcast':'Sending is disabled','primary');send.disabled=!c.live_sending_enabled;send.addEventListener('click',()=>campaignAction(c,'approve',{review_digest:c.review_digest,confirm_recipients:permission.check.checked,confirm_message:message.check.checked,confirm_cost_allowance:cost.check.checked,confirm_wallet:wallet.check.checked,confirm_partial_budget:partial?.check.checked||false,confirm_review_history:history?.check.checked||false,confirmation:input.value==='SEND'?'SEND '+c.id:input.value}));detail.append(send);
      detail.append(node('p','This is the final approval. Once confirmed, real paid SMS starts automatically within the reviewed schedule and sending hours. Preparing a review alone sends nothing.','hint'));
    }
    card.append(detail);
    const actions=node('div',undefined,'actions');
    if(['scheduled','running','waiting_delivery'].includes(c.state)){const pause=node('button','Pause');pause.addEventListener('click',()=>campaignAction(c,'pause'));actions.append(pause);}
    if(['paused','pilot_review'].includes(c.state)){const resume=node('button',c.state==='pilot_review'?'Approve pilot & resume':'Resume');resume.disabled=!c.live_sending_enabled;resume.addEventListener('click',()=>campaignAction(c,'resume'));actions.append(resume);}
    if(c.state==='needs_review'){const failureReview=checkRow('I reviewed the delivery failures and want to continue within the original limits.');card.append(failureReview.label);const resume=node('button','Resume after failure review');resume.disabled=!c.live_sending_enabled;resume.addEventListener('click',()=>campaignAction(c,'resume_reviewed',{confirm_failures:failureReview.check.checked}));actions.append(resume);}
    if(c.can_defer_delivery_review){const defer=node('button','Review delivery after sending');defer.disabled=!c.live_sending_enabled;defer.addEventListener('click',()=>campaignAction(c,'defer_delivery_review'));actions.append(defer);}
    if(c.can_speed_up){const faster=node('button','Send batches faster');faster.disabled=!c.live_sending_enabled;faster.addEventListener('click',()=>campaignAction(c,'speed_up'));actions.append(faster);}
    const report=node('button','Refresh delivery report');report.disabled=c.send_count===0;report.addEventListener('click',()=>campaignAction(c,'report'));actions.append(report);
    if(c.state==='needs_review'&&c.active_batch===undefined){const reconcile=node('button','Reconcile submission records');reconcile.addEventListener('click',()=>campaignAction(c,'reconcile'));actions.append(reconcile);}
    if(!['completed','canceled'].includes(c.state)){const cancel=node('button','Cancel unsubmitted work');cancel.addEventListener('click',()=>campaignAction(c,'cancel'));actions.append(cancel);}
    card.append(actions);const saved=view.get(c.id);if(saved?.digest===c.review_digest){detail.open=saved.open;[...card.querySelectorAll('input[type=checkbox]')].forEach((x,i)=>x.checked=saved.checks[i]||false);const input=card.querySelector('input[type=text]');if(input)input.value=saved.confirmation;}$('campaigns').append(card);
  }
}
async function pollAudience(){
  const job=await api('/api/preflight-status');$('audience-result').textContent=job.stage+(job.processed?` · ${format(job.processed)} contacts read`:'');
  if(job.state==='running'){audiencePoll=setTimeout(()=>pollAudience().catch(e=>feedback(e.message,true)),1000);return;}
  $('check-audience').disabled=false;if(job.state==='complete'){currentContext.last_preflight=job.snapshot;renderSnapshot(job.snapshot);feedback(currentContext.mode === 'demo' ? 'Sample audience reviewed.' : 'Live audience check complete. No messages sent.');}else feedback(job.error||'Audience check stopped.',true);
}
async function init(){
  token=(await api('/api/session')).token;currentContext=await api('/api/context');
  $('preview-brand').textContent = currentContext.brand;
  $('sender-label').textContent = currentContext.sender || 'No sender configured';
  $('message').placeholder = currentContext.brand + ': Your campaign message. Reply STOP to opt out.';
  $('check-connection').hidden = currentContext.mode === 'demo';
  if (currentContext.mode === 'hosted') {
    $('runtime-note').textContent = 'The background worker keeps scheduled campaigns running after you close this tab.';
    $('draft-location').textContent = 'Shared drafts';
  }
  if (currentContext.mode === 'demo') $('check-audience').textContent = 'Review sample audience';
  $('app-mode').textContent=currentContext.mode==='demo'?'OFFLINE DEMO':currentContext.sending_enabled?'Ready · approval required':'Sending disabled';
  for(const item of currentContext.audiences){const row=node('div',undefined,'audience'),check=node('input');check.type='checkbox';check.name='audience';check.value=item.key;check.id='audience-'+item.key;check.checked=currentContext.last_preflight?currentContext.last_preflight.audiences.includes(item.key):item.key==='candidates';const label=node('label');label.htmlFor=check.id;label.append(node('strong',item.name),node('small',item.note));row.append(check,label,node('span',format(item.records),'count'));$('audiences').append(row);check.addEventListener('change',()=>{renderSnapshot(currentContext.last_preflight);preview();});}
  renderConnection(currentContext.connection);renderDrafts(currentContext.drafts);renderSnapshot(currentContext.last_preflight);renderCampaigns(currentContext.campaigns);await preview();
  setInterval(async()=>{if(!submitting){try{renderCampaigns(await api('/api/campaigns'));}catch(e){}}},5000);
}
$('message').addEventListener('input',()=>{$('bubble').textContent=$('message').value||'Your message will appear here.';clearTimeout(previewTimer);previewTimer=setTimeout(preview,200);});
$('save').addEventListener('click',async()=>{try{await api('/api/drafts',payload());feedback('Draft saved. No messages sent or scheduled.');currentContext=await api('/api/context');renderDrafts(currentContext.drafts);}catch(e){feedback(e.message,true);}});
$('check-connection').addEventListener('click',async()=>{const button=$('check-connection');button.disabled=true;button.textContent='Checking…';try{const result=await api('/api/check-connection',{});renderConnection(result);if(result.status.startsWith('Connected'))feedback('Read-only Bird connection verified. No messages sent.');else feedback(`${result.status}. ${result.reason||''}`.trim(),true);}catch(e){feedback(e.message,true);}finally{button.disabled=false;button.textContent='Check connection';}});
$('check-audience').addEventListener('click',async()=>{try{$('check-audience').disabled=true;await api('/api/preflight',{audiences:selectedAudiences()});await pollAudience();}catch(e){$('check-audience').disabled=false;feedback(e.message,true);}});
$('send').addEventListener('click',async()=>{try{if(!currentSnapshot)throw new Error('Run the audience check for your selected groups first.');await api('/api/campaigns',payload());renderCampaigns(await api('/api/campaigns'));feedback('Launch review prepared. No messages sent or scheduled.');}catch(e){feedback(e.message,true);}});
$('use-all').addEventListener('click',()=>{if(currentSnapshot){$('recipient-limit').value=currentSnapshot.counts.us_not_blocked||1;feedback('Recipient limit set to all checked U.S. numbers. Review the history flags and budget before approval.');}});
init().catch(e=>feedback(e.message,true));

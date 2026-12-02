// Builds preview/index.html: the real UI plus the real .gs backend running against an in-memory Sheet.
const fs = require('fs');
const path = require('path');
const src = path.join(__dirname, '..', 'src');
const read = (f) => fs.readFileSync(path.join(src, f), 'utf8');

const browserMock = `
<script>
(function(){
  function makeSheet(name){var data=[];var w=function(){return data.reduce(function(m,r){return Math.max(m,r.length)},0)};
    var sh={_data:data,getName:function(){return name},getLastRow:function(){return data.length},getLastColumn:w,
      appendRow:function(r){data.push(r.slice())},setFrozenRows:function(){return sh},
      getRange:function(r,c,nr,nc){nr=nr||1;nc=nc||1;return{
        getValues:function(){var o=[];for(var i=0;i<nr;i++){var row=[];for(var j=0;j<nc;j++){var v=(data[r-1+i]||[])[c-1+j];row.push(v===undefined?'':v)}o.push(row)}return o},
        setValues:function(vals){vals.forEach(function(row,i){while(data.length<r+i)data.push([]);row.forEach(function(v,j){data[r-1+i][c-1+j]=v})});return{setFontWeight:function(){}}},
        setFontWeight:function(){}}}};return sh}
  var sheets={};
  var ss={getSheetByName:function(n){return sheets[n]||null},insertSheet:function(n){return sheets[n]=makeSheet(n)},
    getSheets:function(){return Object.keys(sheets).map(function(k){return sheets[k]})},deleteSheet:function(s){delete sheets[s.getName()]},
    getSpreadsheetTimeZone:function(){return 'America/New_York'},getUrl:function(){return '#sheet'}};
  function formatDate(d,tz,fmt){var p={};new Intl.DateTimeFormat('en-CA',{timeZone:tz,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(d).forEach(function(x){p[x.type]=x.value});
    return fmt.replace("'T'",'T').replace('yyyy',p.year).replace('MM',p.month).replace('dd',p.day).replace('HH',p.hour).replace('mm',p.minute).replace('ss',p.second)}
  window.SpreadsheetApp={getActive:function(){return ss},getUi:function(){return{createMenu:function(){return{addItem:function(){return this},addToUi:function(){}}}}}};
  window.Session={getActiveUser:function(){return{getEmail:function(){return 'lead@example.com'}}},getScriptTimeZone:function(){return 'America/New_York'}};
  window.Utilities={formatDate:formatDate};
  window.LockService={getScriptLock:function(){return{waitLock:function(){},releaseLock:function(){}}}};
  window.__drafts=[];
  window.GmailApp={createDraft:function(to,s,b){window.__drafts.push({to:to,subject:s,body:b});return{getId:function(){return 'd'+window.__drafts.length}}}};
  window.ScriptApp={getProjectTriggers:function(){return[]}};
})();
</script>`;

const backend = ['Config.gs', 'Rules.gs', 'Store.gs', 'Api.gs', 'Intake.gs', 'Setup.gs'].map(read).join('\n;\n');
const wire = `
<script>
${backend}
setupTracker();
seedDemoRequests();
window.__frontOfficeMock = { api_bootstrap: api_bootstrap, api_board: api_board, api_request: api_request, api_preview: api_preview,
  api_create: api_create, api_act: api_act, api_update: api_update };
</script>`;

let html = read('Index.html').replace('<meta charset="utf-8">', '<meta charset="utf-8">\n  <meta name="viewport" content="width=device-width, initial-scale=1">\n  <title>Valor Front Office</title>').replace(/<\?!= include\('(\w+)'\); \?>/g, (_, n) => (n === 'App' ? browserMock + wire + read('App.html') : read(n + '.html')));
fs.mkdirSync(path.join(__dirname, '..', 'preview'), { recursive: true });
fs.writeFileSync(path.join(__dirname, '..', 'preview', 'index.html'), html);
console.log('preview/index.html', html.length, 'bytes');

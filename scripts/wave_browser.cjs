// Run only against detached local examples from the historical acceptance directory.
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const {pathToFileURL}=require("node:url");
const path=require("node:path");
const fs=require("node:fs");
const root=path.resolve(process.argv[2]);
const cases=JSON.parse(fs.readFileSync(path.join(root,"pages.json")));
const results=[];
(async()=>{
const browser=await chromium.launch({
  ...(process.env.WAVE_CHROMIUM ? {executablePath:process.env.WAVE_CHROMIUM} : {}),
  args:["--disable-gpu","--renderer-process-limit=1","--js-flags=--max-old-space-size=160","--disable-background-networking"]
});
try {
 for(const [id,record] of Object.entries(cases)){
  const url=pathToFileURL(path.join(root,id+".html")).href;
  const count=record.members.length;
  const widths=record.fixture?[1360,1024,390]:[1360,390];
  for(const width of widths){
   const p=await browser.newPage({viewport:{width,height:960},offline:true});
   const errors=[];
   p.on("pageerror",e=>errors.push(e.message));
   p.on("request",req=>{ if(!req.url().startsWith("file:"))errors.push(req.url()) });
   await p.goto(url);
   const visible=p.locator("article:visible");
   assert.equal(await visible.count(),count);
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
   for (const [i,member] of record.members.entries()){
      const row=await visible.nth(i).innerText();
      assert(row.includes(member),member);
      assert(row.includes("日线")&&row.includes("预案"),row.slice(0,160));
   }
   const key=id+"-"+width;
   await p.screenshot({path:path.join(root,key+".png")});
   await p.click("#cards");
   await p.screenshot({path:path.join(root,key+"-cards.png")});
   await p.click("#table");
   await p.locator("summary").first().focus();
   await p.keyboard.press("Enter");
   assert.equal(await p.locator("details[open]").count(),1);
   await p.click("#all");
   assert.equal(await p.locator("details[open]").count(),count);
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
   await p.click("#intra");
   await p.selectOption("#sort","distance");
   await p.fill("#query","not-a-real-index");
   assert.equal(await visible.count(),0);
   assert.equal(await p.locator("output").textContent(),"已显示 0 / 共 "+count);
   await p.emulateMedia({media:"print"});
   assert.equal(await visible.count(),count);
   if(width===1360){
      const bytes=await p.pdf({path:path.join(root,id+".pdf"),format:"A4",printBackground:true});
      assert.equal(bytes.subarray(0,5).toString(),"%PDF-");
      assert(bytes.length>10000);
   }
   await p.emulateMedia({media:"screen"});
   await p.click("#reset");
   assert.equal(await visible.count(),count);
   assert.deepEqual(errors,[]);
   await p.close();
   const plain=await browser.newPage({javaScriptEnabled:false,offline:true,viewport:{width,height:960}});
   await plain.goto(url);
   assert.equal(await plain.locator("article:visible").count(),count);
   for(const [i,member] of record.members.entries()){
      assert((await plain.locator("article").nth(i).innerText()).includes(member));
   }
   assert.equal(await plain.evaluate(()=>document.documentElement.scrollWidth),width);
   await plain.close();
   results.push({id,width,count});
   console.log(key,count);
  }
 }
 fs.writeFileSync(path.join(root,"browser.json"),JSON.stringify({browser:browser.version(),results}));
} finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

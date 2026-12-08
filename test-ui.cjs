const {chromium} = require('playwright');
const fs = require('fs');
const path = require('path');
(async()=>{
 const browser = await chromium.launch({channel:'msedge',headless:true});
 const ctx=await browser.newContext({viewport:{width:1440,height:1000}});
 const page=await ctx.newPage();
 const errors=[]; const checks=[];
 function listen(p){p.on('pageerror',err=>errors.push(err.message));p.on('console',msg=>{if(msg.type()==='error')errors.push(msg.text())});}
 listen(page);
 const base=process.env.TEST_URL||'http://127.0.0.1:8768';
 const out=path.join(__dirname,'../qa');fs.mkdirSync(out,{recursive:true});
 function check(ok,msg){if(!ok)throw new Error(msg);checks.push(msg)}
 async function enter(p){const button=p.getByRole('button',{name:'Enter site',exact:true});if(await button.count()){await button.click();await p.waitForLoadState('networkidle');}}

 await page.goto(base,{waitUntil:'networkidle'});await enter(page);await page.locator('.scene').first().waitFor({timeout:20000});
 check(await page.locator('.scene').count()===6,'首页六情境');
 await page.screenshot({path:path.join(out,'home-desktop.png'),fullPage:true});
 await page.getByRole('button',{name:'创建一间课堂'}).click();
 await page.locator('#class-title').fill('课堂交互验证');
 await page.getByRole('button',{name:'生成角色卡'}).click();
 await page.waitForSelector('.group-panel'); await page.waitForLoadState('networkidle');
 const teacherToken=new URL(page.url()).hash.split('teacher=')[1];
 const auth={Authorization:'Bearer '+teacherToken};
 const teacher=await (await ctx.request.get(base+'/api/teacher',{headers:auth})).json();
 check(teacher.groups.length===6&&teacher.groups.every(g=>g.roles.length===5),'6组30角色生成');
 await page.screenshot({path:path.join(out,'teacher-desktop.png'),fullPage:true});
 const mobile=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
 const student=await mobile.newPage();listen(student);
 const tokens=teacher.groups[0].roles.map(r=>r.token);
 await student.goto(base,{waitUntil:'networkidle'});await enter(student);await student.locator('.scene').first().waitFor({timeout:20000});await student.goto(base+'/#student='+tokens[0],{waitUntil:'networkidle'});await student.locator('.cover').waitFor({timeout:20000});
 check(await student.locator('.cover').count()===1,'学生默认封存线索');
 await student.getByRole('button',{name:'打开我的信息卡'}).click();
 check(await student.locator('.clue').count()===1,'学生只显示一张卡');
 check(await student.locator('#submit-answer').isDisabled(),'五人确认前禁止提交');
 await student.screenshot({path:path.join(out,'student-mobile.png'),fullPage:true});
 check(await student.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'手机无横向溢出');
 const payload=await(await mobile.request.get(base+'/api/student',{headers:{Authorization:'Bearer '+tokens[0]}})).json();
 check(!JSON.stringify(payload).includes('solution')&&!JSON.stringify(payload).includes('token'),'学生接口无答案与其他令牌');
 await page.getByRole('button',{name:'开始讨论',exact:true}).click();
 await student.getByRole('button',{name:'我已与另外四位同伴交流'}).click();
 for(const t of tokens.slice(1))await mobile.request.post(base+'/api/student/ready',{headers:{Authorization:'Bearer '+t},data:{ready:true}});
 await student.waitForFunction(()=>!document.querySelector('#submit-answer').disabled,{timeout:15000});
 const first=teacher.groups[0];
 for(const f of first.fields){await student.locator('#field-'+f.key).selectOption(first.solution[f.key])}
 await student.getByRole('button',{name:'提交小组结案',exact:true}).click();
 await student.getByText('五条线索对上了。任务完成！').waitFor();
 check(true,'五角色确认后成功提交并显示完成');
 await page.bringToFront();
 await page.getByText('本组已完成任务',{exact:true}).waitFor({timeout:45000});
 check(true,'学生提交同步教师工作台');
 await page.getByRole('button',{name:'重置本轮'}).click();
 await page.getByRole('button',{name:'确认重置'}).click();
 await student.bringToFront();
 await student.waitForFunction(()=>document.querySelector('#readiness').innerText.includes('0 / 5'),{timeout:15000});
 check(await student.locator('#submit-answer').isDisabled(),'重置同步到学生并重新禁用提交');
 await student.reload({waitUntil:'networkidle'});
 check(await student.locator('#field-time').inputValue()===first.solution.time,'刷新保留本机草稿');
 await student.goto(base,{waitUntil:'networkidle'});
 await student.screenshot({path:path.join(out,'home-mobile.png'),fullPage:true});
 check(await student.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'手机首页无横向溢出');
 const bad=await ctx.newPage();listen(bad);await bad.goto(base+'/#student=invalid',{waitUntil:'networkidle'});
 check(await bad.getByRole('heading',{name:'暂时打不开这间课堂'}).count()===1,'无效角色显示可恢复错误页');
 const allowedErrors=errors.filter(x=>!x.includes('401 (Unauthorized)'));
 check(allowedErrors.length===0,'无JavaScript和CSP控制台错误: '+JSON.stringify(allowedErrors));
 const report={checks,errors:allowedErrors,passed:true};fs.writeFileSync(path.join(out,'ui-checks.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));await browser.close();
})().catch(err=>{console.error(err.message);process.exit(1)});

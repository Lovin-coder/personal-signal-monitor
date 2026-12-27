// SC example adapter. The caller must supply a test host.
((factory,run,host)=>{
  if(!host || typeof host.exec_command!=="function")throw Error("mock host required");
  if(!/^sc37-\d{8}-(0915|1615)$/.test(run))throw Error("expected a planned SC slot");
  const task="sichuan_talent_introduction";
  const endings=[
    ["personal-signal-monitor/tools/research.py","research"],
    ["personal-signal-monitor/run_psm.py retrieval rpc","compat"]
  ];
  const io=new Proxy({}, {get(_,name){
    if(name!=="exec_command")return host[name];
    return request=>{
      const found=endings.find(([tail])=>request.cmd.endsWith(tail));
      if(!found)throw Error("unsupported SC bridge");
      const cmd=request.cmd.slice(0,-found[0].length)+"personal-signal-monitor/examples/sc_trial/trial.py "+found[1]+" "+run;
      return host.exec_command({...request,cmd});
    };
  }});
  const m=factory(task,io);
  const methods={web:["open","search"],bailian:["bailian_web_search"],firecrawl:["firecrawl_search","firecrawl_scrape"]};
  return {
    researchFor:(period,subject)=>{
      const ask=m.researchFor(period,subject);
      return input=>{
        if(input.op==="source"){
          if(!["web","firecrawl"].includes(input.provider)||!methods[input.provider].includes(input.tool))
            throw Error("not an SC source");
        }else if(!["web_find","web_click","pdf_page","document","image","find","open","tavily","extract","page","read","excerpt","verify","context","brief"].includes(input.op))
          throw Error("not an SC operation");
        return ask(input);
      };
    },
    call:(provider,tool,params,options)=>{
      const usage=provider==="firecrawl"&&tool==="firecrawl_credit_usage";
      if(!usage&&(!Object.hasOwn(methods,provider)||!methods[provider].includes(tool)))throw Error("provider outside SC trial");
      return m.call(provider,tool,params,options);
    },
    status:m.status,policy:m.policy,credit:m.credit
  };
})

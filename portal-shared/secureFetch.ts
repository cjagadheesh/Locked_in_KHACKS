/** Add CSRF protection to same-origin API mutations, including login and evidence uploads. */
export function installSecureFetch(){
 const state=window as Window & {mintzsSecureFetchInstalled?:boolean};
 if(state.mintzsSecureFetchInstalled)return;state.mintzsSecureFetchInstalled=true;
 const original=window.fetch.bind(window);let pending:Promise<string>|null=null;
 const token=()=>pending??(pending=original('/api/security/csrf',{credentials:'include',cache:'no-store'}).then(async r=>{if(!r.ok)throw new Error('Unable to establish a secure session');return (await r.json()).token}).catch(e=>{pending=null;throw e}));
 window.fetch=async(input:RequestInfo|URL,options:RequestInit={})=>{
  const url=new URL(input instanceof Request?input.url:String(input),window.location.href);
  const method=(options.method||(input instanceof Request?input.method:'GET')).toUpperCase();
  if(url.origin!==window.location.origin||!url.pathname.startsWith('/api/')||!['POST','PUT','PATCH','DELETE'].includes(method))return original(input,options);
  const headers=new Headers(options.headers||(input instanceof Request?input.headers:undefined));headers.set('X-CSRF-Token',await token());
  const requestOptions={...options,credentials:'include' as RequestCredentials,headers};
  let result=await original(input,requestOptions);
  if(result.status===403){const body=await result.clone().json().catch(()=>({}));if(body.code==='csrf_required'){
   pending=null;headers.set('X-CSRF-Token',await token());result=await original(input,requestOptions);
  }}return result;
 };
}

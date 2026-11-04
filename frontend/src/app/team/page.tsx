"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type Membership = { tenant_id: string; tenant_name: string; role: string };
type Me = { email: string | null; memberships: Membership[]; is_platform_admin: boolean };
type Invite = { invitation_id: string; invitation_pin: string | null; email_sent: boolean; pin_expires_at: string | null; expires_at: string };
type Member = { user_id: string; email: string | null; role: string; status: string };

export default function TeamPage() {
  const [me,setMe]=useState<Me|null>(null);
  const [tenantId,setTenantId]=useState("");
  const [email,setEmail]=useState("");
  const [role,setRole]=useState<"doctor"|"medical_staff"|"hospital_admin">("doctor");
  const [invite,setInvite]=useState<Invite|null>(null);
  const [members,setMembers]=useState<Member[]>([]);
  const [notice,setNotice]=useState("");
  const [busy,setBusy]=useState(false);
  useEffect(()=>{fetch(`${API}/v1/auth/me`,{credentials:"include"}).then(async r=>{if(!r.ok)throw new Error("Please sign in to manage your team.");return r.json()}).then((data:Me)=>{setMe(data);const first=data.memberships.find(m=>m.role==="hospital_admin");if(first)setTenantId(first.tenant_id)}).catch(e=>setNotice(e.message))},[]);
  useEffect(()=>{if(!tenantId)return;fetch(`${API}/v1/tenants/${tenantId}/members`,{credentials:"include"}).then(async r=>{if(!r.ok)throw new Error("Unable to load hospital team.");return r.json()}).then(setMembers).catch(e=>setNotice(e.message))},[tenantId]);
  const admins=me?.memberships.filter(m=>m.role==="hospital_admin")||[];
  async function createInvite(event:React.FormEvent){event.preventDefault();setBusy(true);setNotice("");setInvite(null);try{const r=await fetch(`${API}/v1/tenants/${tenantId}/invitations`,{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:email.trim(),role})});const data=await r.json();if(!r.ok)throw new Error(data.detail||"Invitation could not be created.");setInvite(data);setNotice(data.email_sent ? "Invitation PIN sent to the team member’s email." : data.invitation_pin ? "Email is in test mode; use the PIN shown below for local testing." : "Invitation created, but email delivery failed. Check your Resend configuration before retrying.");}catch(e){setNotice(e instanceof Error?e.message:"Something went wrong.")}finally{setBusy(false)}}
  if(notice==="Please sign in to manage your team.")return <main className="management-page"><div className="management-card"><h1>Sign in required</h1><Link href="/login" className="management-primary">Sign in</Link></div></main>;
  return <main className="management-page"><header className="management-header"><Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link><Link href="/" className="management-back">← Workspace</Link></header><div className="management-content">
    <div className="management-intro"><p className="eyebrow">HOSPITAL ADMINISTRATION</p><h1>Build your <em>care team.</em></h1><p>Invite authorised colleagues to your hospital workspace. Each invitation is restricted to one verified work email.</p></div>
    {!admins.length ? <section className="management-card"><h2>Hospital administrator access required</h2><p>This account does not have a hospital administrator membership. Ask your platform administrator or hospital owner to provision your role.</p></section> :
    <div className="management-grid"><section className="management-card"><div className="management-card-head"><span className="management-icon">＋</span><div><h2>Invite a team member</h2><p>Choose their hospital and access role.</p></div></div><form className="management-form" onSubmit={createInvite}>
      <label>Hospital workspace<select value={tenantId} onChange={e=>setTenantId(e.target.value)}>{admins.map(m=><option key={m.tenant_id} value={m.tenant_id}>{m.tenant_name}</option>)}</select></label>
      <label>Work email<input required type="email" value={email} onChange={e=>setEmail(e.target.value)} placeholder="colleague@hospital.com"/></label>
      <label>Access role<select value={role} onChange={e=>setRole(e.target.value as typeof role)}><option value="doctor">Doctor — review and approve summaries</option><option value="medical_staff">Medical staff — prepare drafts, no sign-off</option><option value="hospital_admin">Hospital administrator — manage team</option></select></label>
      <button className="management-primary" disabled={busy||!tenantId}>{busy?"Creating invitation…":"Create secure invitation"} <span>↗</span></button></form>
      {notice&&<p className="management-notice" role="status">{notice}</p>}
      {invite&&<div className="management-invite"><strong>Invitation ready</strong><p>One-time PIN issued for this email. It expires {invite.pin_expires_at ? new Date(invite.pin_expires_at).toLocaleString() : "in ten minutes"}.</p>{invite.invitation_pin && <div className="management-copy-row"><input readOnly value={invite.invitation_pin}/><button type="button" onClick={()=>navigator.clipboard.writeText(invite.invitation_pin || "")}>Copy PIN</button></div>}<small>{invite.email_sent ? "The invitee should check their inbox." : invite.invitation_pin ? "Local/test mode: share this PIN securely." : "Email delivery failed. Verify Resend configuration."} · Invitation ID: {invite.invitation_id}</small></div>}
      <div className="management-team-list"><div className="management-team-heading"><strong>Current team</strong><span>{members.length} members</span></div>{members.length ? members.map(member=><div className="management-team-row" key={member.user_id}><span className="management-team-avatar">{(member.email||"U").slice(0,1).toUpperCase()}</span><span className="management-team-person"><strong>{member.email||"No email"}</strong><small>{member.role.replace("_"," ")}</small></span><em className={member.status==="active"?"active":""}>{member.status}</em></div>) : <p className="management-team-empty">No team members are listed yet.</p>}</div>
    </section><aside className="management-side"><div className="management-side-mark">✳</div><h2>Right access. Right people.</h2><ul><li><b>Doctor:</b> can review and approve clinical summaries, subject to policy.</li><li><b>Medical staff:</b> can prepare and edit drafts, but cannot sign off.</li><li><b>Hospital administrator:</b> can invite users and manage the hospital workspace.</li><li>PINs expire in ten minutes, allow five attempts and can only be used once.</li></ul><div className="management-side-foot">Managing <strong>{admins.find(m=>m.tenant_id===tenantId)?.tenant_name}</strong></div></aside></div>}
  </div></main>
}

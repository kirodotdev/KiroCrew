/** Frontend eligibility only. Backend performs authoritative archive validation. */
export async function inspectPluginZip(file,expectedName,maxBytes){
  if(!file)return 'missing'
  if(file.name!==expectedName)return 'name'
  if(!Number.isSafeInteger(file.size)||file.size<4||file.size>maxBytes)return 'size'
  try{
    const header=new Uint8Array(await file.slice(0,4).arrayBuffer())
    if(header.length!==4||header[0]!==0x50||header[1]!==0x4b||header[2]!==3||header[3]!==4)return 'format'
  }catch(_){return 'read'}
  return null
}

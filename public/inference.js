let pipelinePromise
async function getModel(){
 if(!pipelinePromise){
 pipelinePromise=(async()=>{
  const {pipeline,env}=await import('https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1/dist/transformers.min.js')
  env.allowLocalModels=false
  env.backends.onnx.wasm.numThreads=1
  return pipeline('text-generation','HuggingFaceTB/SmolLM2-360M-Instruct',{
    dtype:'q4',device:'wasm',progress_callback:p=>{
     if(p.status==='progress'&&p.file.endsWith('.onnx'))postMessage({status:'Downloading model · '+Math.round(p.progress)+'%'})
     if(p.status==='done'&&p.file.endsWith('.onnx'))postMessage({status:'Preparing local model…'})
    }})
 })().catch(e=>{pipelinePromise=null;throw Error('Model could not load. Check your connection and available browser memory.')})
 }
 return pipelinePromise
}

self.onmessage=async({data:messages})=>{
 try{
  const generate=await getModel()
  postMessage({status:'Generating on this device…'})
  const output=await generate(messages,{max_new_tokens:76,do_sample:false,return_full_text:false})
  const result=output[0].generated_text
  const answer=typeof result==='string'?result:result.at(-1).content
  if(!answer?.trim())throw Error('No text returned. Try a different question.')
  postMessage({answer,model:'SmolLM2 360M'})
 }catch(err){postMessage({error:err.message})}
}

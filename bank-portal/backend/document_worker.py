"""Resource-bounded format inspection in a separate process. Never renders or executes documents."""
import io,json,resource,sys,warnings
resource.setrlimit(resource.RLIMIT_CPU,(4,4))
resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
resource.setrlimit(resource.RLIMIT_FSIZE,(0,0))
data=sys.stdin.buffer.read(1048577)
try:
    if not data or len(data)>1048576:raise ValueError('Invalid document size')
    if data.startswith(b'%PDF-'):
        from pypdf import PdfReader
        pdf=PdfReader(io.BytesIO(data),strict=True)
        if pdf.is_encrypted:raise ValueError('Encrypted documents are not supported')
        root=pdf.trailer['/Root']
        if any(k in root for k in ('/OpenAction','/AA','/AcroForm')):raise ValueError('Active PDF content is not allowed')
        names=root.get('/Names',{})
        if hasattr(names,'get_object'):names=names.get_object()
        if any(k in names for k in ('/JavaScript','/EmbeddedFiles')):raise ValueError('Embedded PDF content is not allowed')
        if not 1<=len(pdf.pages)<=30:raise ValueError('Use a PDF with 1 to 30 pages')
        for page in pdf.pages:
            if '/AA' in page:raise ValueError('Active PDF content is not allowed')
            for reference in page.get('/Annots',[]):
                item=reference.get_object()
                if any(k in item for k in ('/A','/AA','/FS','/RichMediaContent')):raise ValueError('PDF actions or attachments are not allowed')
        mime='application/pdf'
    else:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS=25000000
        warnings.simplefilter('error',Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ('PNG','JPEG') or getattr(image,'n_frames',1)!=1:raise ValueError('Use a static PNG or JPEG image')
            if image.width*image.height>25000000:raise ValueError('Image is too large')
            mime={'PNG':'image/png','JPEG':'image/jpeg'}[image.format]
            image.verify()
    print(json.dumps({'mime':mime}))
except Exception:
    print(json.dumps({'error':'The document could not be safely validated. Use a static PDF, PNG or JPEG without active content.'}))
    sys.exit(2)

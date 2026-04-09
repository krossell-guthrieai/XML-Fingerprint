let pdfDoc = null;
let pageNum = 1;
let pageRendering = false;
let pageNumPending = null;
let canvas, ctx, currentViewport;

function renderPage(num) {
    pageRendering = true;
    
    pdfDoc.getPage(num).then(function(page) {
        // Calculate dynamic scale to fit the container width
        const unscaledViewport = page.getViewport({scale: 1.0});
        const container = document.getElementById('pdf-container');
        const padding = 32; // Accommodate standard padding
        const availableWidth = container.clientWidth - padding;
        const dynamicScale = availableWidth / unscaledViewport.width;
        
        currentViewport = page.getViewport({scale: dynamicScale});
        
        canvas.height = currentViewport.height;
        canvas.width = currentViewport.width;

        // update the overlay to match canvas dimensions
        const wrapper = document.getElementById('canvas-wrapper');
        if(wrapper) {
            wrapper.style.width = canvas.width + 'px';
            wrapper.style.height = canvas.height + 'px';
        }

        const renderContext = {
            canvasContext: ctx,
            viewport: currentViewport
        };
        const renderTask = page.render(renderContext);

        renderTask.promise.then(function() {
            pageRendering = false;
            if (pageNumPending !== null) {
                renderPage(pageNumPending);
                pageNumPending = null;
            }
        });
    });

    document.getElementById('page-num').textContent = num;
}

function queueRenderPage(num) {
    if (pageRendering) {
        pageNumPending = num;
    } else {
        renderPage(num);
    }
}

function onPrevPage() {
    if (pageNum <= 1) return;
    pageNum--;
    queueRenderPage(pageNum);
}

function onNextPage() {
    if (pageNum >= pdfDoc.numPages) return;
    pageNum++;
    queueRenderPage(pageNum);
}

// Bounding Box Logic
let isDrawing = false;
let startX = 0;
let startY = 0;
let selectionBoxPath = null;

function initBoundingBox(overlay, box) {
    overlay.addEventListener('mousedown', (e) => {
        isDrawing = true;
        const rect = overlay.getBoundingClientRect();
        startX = e.clientX - rect.left;
        startY = e.clientY - rect.top;
        
        box.classList.remove('hidden');
        box.style.left = startX + 'px';
        box.style.top = startY + 'px';
        box.style.width = '0px';
        box.style.height = '0px';
        
        document.getElementById('xml-status').textContent = 'Selecting...';
    });

    overlay.addEventListener('mousemove', (e) => {
        if (!isDrawing) return;
        const rect = overlay.getBoundingClientRect();
        const currentX = e.clientX - rect.left;
        const currentY = e.clientY - rect.top;
        
        const x = Math.min(startX, currentX);
        const y = Math.min(startY, currentY);
        const w = Math.abs(currentX - startX);
        const h = Math.abs(currentY - startY);
        
        box.style.left = x + 'px';
        box.style.top = y + 'px';
        box.style.width = w + 'px';
        box.style.height = h + 'px';
    });

    overlay.addEventListener('mouseup', (e) => {
        if (!isDrawing) return;
        isDrawing = false;
        
        const rect = overlay.getBoundingClientRect();
        const endX = e.clientX - rect.left;
        const endY = e.clientY - rect.top;
        
        const xMin = Math.min(startX, endX);
        const yMin = Math.min(startY, endY);
        const xMax = Math.max(startX, endX);
        const yMax = Math.max(startY, endY);

        // Discard very small boxes (accidental clicks)
        if (Math.abs(xMax - xMin) < 5 || Math.abs(yMax - yMin) < 5) {
            box.classList.add('hidden');
            document.getElementById('xml-status').textContent = 'Selection cleared.';
            return;
        }

        document.getElementById('xml-status').textContent = 'Extracting XML...';
        
        // Convert pixel coordinates to PDF point coordinates
        // viewport.convertToPdfPoint returns [x, y]
        const ptTopLeft = currentViewport.convertToPdfPoint(xMin, yMin);
        const ptBottomRight = currentViewport.convertToPdfPoint(xMax, yMax);
        
        const [pdfX0, pdfY0] = ptTopLeft;
        const [pdfX1, pdfY1] = ptBottomRight;

        // Since the canvas is scaled, convertToPdfPoint handles the scale logic for us!
        
        // Ensure standard rect ordering (x0, y0, x1, y1) where x0 < x1 and y0 < y1 
        // Note: PDF coordinate system usually has (0,0) at bottom-left, but PyMuPDF 
        // with default settings uses (0,0) at top-left. convertToPdfPoint is 
        // depending on the PDF's internal representation, but standard is handled correctly.
        const x0 = Math.min(pdfX0, pdfX1);
        const y0 = Math.min(pdfY0, pdfY1);
        const x1 = Math.max(pdfX0, pdfX1);
        const y1 = Math.max(pdfY0, pdfY1);
        
        // Update the manual coordinate text boxes
        const mx0 = document.getElementById('manual-x0');
        const my0 = document.getElementById('manual-y0');
        const mx1 = document.getElementById('manual-x1');
        const my1 = document.getElementById('manual-y1');
        if (mx0) mx0.value = parseFloat(x0.toFixed(1));
        if (my0) my0.value = parseFloat(y0.toFixed(1));
        if (mx1) mx1.value = parseFloat(x1.toFixed(1));
        if (my1) my1.value = parseFloat(y1.toFixed(1));

        const reqValues = {
            filename: PDF_FILENAME,
            page_number: pageNum,
            x0: x0,
            y0: y0,
            x1: x1,
            y1: y1,
            include_vectors: document.getElementById('include-vectors')?.checked || false
        };

        // Make HTMX call manually to inject the result
        htmx.ajax('POST', '/api/extract_xml', {
            target: '#xml-view',
            values: reqValues
        }).then(() => {
            document.getElementById('xml-status').textContent = 'XML Extracted.';
            // Trigger syntax highlighting
            const codeBlock = document.querySelector('#xml-view code');
            if (codeBlock && typeof hljs !== 'undefined') {
                hljs.highlightElement(codeBlock);
            }
        }).catch(err => {
            console.error('Extraction failed:', err);
            document.getElementById('xml-status').textContent = 'Error extracting XML.';
        });
    });

    // Handle manual coordinate extraction
    const manualBtn = document.getElementById('manual-extract-btn');
    if (manualBtn) {
        manualBtn.addEventListener('click', () => {
            const x0 = parseFloat(document.getElementById('manual-x0').value);
            const y0 = parseFloat(document.getElementById('manual-y0').value);
            const x1 = parseFloat(document.getElementById('manual-x1').value);
            const y1 = parseFloat(document.getElementById('manual-y1').value);
            
            if(isNaN(x0) || isNaN(y0) || isNaN(x1) || isNaN(y1)) {
                alert("Please enter valid numbers for all coordinates.");
                return;
            }
            
            document.getElementById('xml-status').textContent = 'Extracting from Coords...';
            
            // Draw visual box on canvas to match
            const ptTopLeft = currentViewport.convertToViewportPoint(x0, y0);
            const ptBottomRight = currentViewport.convertToViewportPoint(x1, y1);
            
            box.classList.remove('hidden');
            box.style.left = ptTopLeft[0] + 'px';
            box.style.top = ptTopLeft[1] + 'px';
            box.style.width = Math.abs(ptBottomRight[0] - ptTopLeft[0]) + 'px';
            box.style.height = Math.abs(ptBottomRight[1] - ptTopLeft[1]) + 'px';

            const reqValues = {
                filename: PDF_FILENAME,
                page_number: pageNum,
                x0: x0,
                y0: y0,
                x1: x1,
                y1: y1,
                include_vectors: document.getElementById('include-vectors')?.checked || false
            };

            htmx.ajax('POST', '/api/extract_xml', {
                target: '#xml-view',
                values: reqValues
            }).then(() => {
                document.getElementById('xml-status').textContent = 'XML Extracted.';
                const codeBlock = document.querySelector('#xml-view code');
                if (codeBlock && typeof hljs !== 'undefined') {
                    hljs.highlightElement(codeBlock);
                }
            });
        });
    }

    // Handle mouse leaving the canvas area
    overlay.addEventListener('mouseleave', () => {
        if(isDrawing) {
            isDrawing = false;
            box.classList.add('hidden');
        }
    });
}

document.addEventListener('DOMContentLoaded', () => {
    // Setup file input UI responsiveness
    const fileInput = document.getElementById('file');
    if (fileInput) {
        fileInput.addEventListener('change', function(e) {
            if (this.files && this.files[0]) {
                const label = this.nextElementSibling.querySelector('span');
                label.textContent = this.files[0].name;
            }
        });
    }

    // Setup PDF Viewer if we are on the viewer page
    if (typeof PDF_URL !== 'undefined') {
        canvas = document.getElementById('pdf-render');
        ctx = canvas.getContext('2d');
        
        // We need to wrap canvas in a container to match its sized
        // and allow overlaying absolutely positioned items correctly
        const container = document.getElementById('pdf-container');
        const overlay = document.getElementById('selection-overlay');
        const box = document.getElementById('selection-box');
        
        // Create wrapper dynamically
        const wrapper = document.createElement('div');
        wrapper.id = 'canvas-wrapper';
        wrapper.className = 'canvas-wrapper';
        
        // Move canvas inside wrapper
        container.insertBefore(wrapper, canvas);
        wrapper.appendChild(canvas);
        wrapper.appendChild(overlay);
        wrapper.appendChild(box);

        document.getElementById('prev-page').addEventListener('click', onPrevPage);
        document.getElementById('next-page').addEventListener('click', onNextPage);

        initBoundingBox(overlay, box);

        pdfjsLib.getDocument(PDF_URL).promise.then(function(pdfDoc_) {
            pdfDoc = pdfDoc_;
            document.getElementById('page-count').textContent = pdfDoc.numPages;
            
            if (pdfDoc.numPages > 1) {
                document.getElementById('prev-page').removeAttribute('disabled');
                document.getElementById('next-page').removeAttribute('disabled');
            }

            renderPage(pageNum);
        }).catch(function(error) {
            console.error('Error loading PDF:', error);
        });
    }
});

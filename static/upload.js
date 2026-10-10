'use strict';
// Keep the photo-specific handle used by the draft and editor state machines.
function uploadPhotoWithProgress(form, onProgress){
 return api.upload('/api/photos', form, onProgress);
}

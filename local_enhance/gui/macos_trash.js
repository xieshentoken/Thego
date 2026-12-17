// FileManager supplies optional out-parameters. No JS references to autoreleased objects.
ObjC.import('Foundation');
function run(argv) {
    const url = $.NSURL.fileURLWithPath(argv[0]);
    if (!$.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError(url, null, null)) {
        throw new Error("FileManager could not move the selection to Trash.");
    }
    return "moved";
}

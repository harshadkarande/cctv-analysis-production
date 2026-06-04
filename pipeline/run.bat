@echo off

start "" python pipeline\detect.py --mode entry --video "C:\Users\rjcha\Desktop\Purpulle\hk\store intelligence\cctv2\Store 2\entry 2.mp4" --camera-id CAM_ENTRY_01 --store-id STORE_BLR_002 --output-dir events --no-display

start "" python pipeline\detect.py --mode zone --video "C:\Users\rjcha\Desktop\Purpulle\hk\store intelligence\cctv2\Store 2\zone.mp4" --camera-id CAM_ZONE_02 --store-id STORE_BLR_002 --output-dir events --no-display

@REM start "" python pipeline\detect.py --mode zone --video "cctv\CAM 1.mp4" --camera-id CAM_ZONE_03 --store-id STORE_BLR_002 --output-dir events --no-display

start "" python pipeline\detect.py --mode billing --video "C:\Users\rjcha\Desktop\Purpulle\hk\store intelligence\cctv2\Store 2\billing_area.mp4" --camera-id CAM_BILLING_04 --store-id STORE_BLR_002 --output-dir events --no-display
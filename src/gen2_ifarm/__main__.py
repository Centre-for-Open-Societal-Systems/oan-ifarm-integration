import uvicorn

uvicorn.run("gen2_ifarm.main:app", host="0.0.0.0", port=8000)

FROM python:3.12-slim
WORKDIR /world
COPY app.py grade.py fixture.json /world/
RUN mkdir -p /var/lib/world /export
ENV WORLD_STATE=/var/lib/world/state.json WORLD_FIXTURE=/world/fixture.json
EXPOSE 80
CMD ["python3", "/world/app.py", "--port", "80"]

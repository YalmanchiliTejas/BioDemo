FROM public.ecr.aws/lambda/python:3.13
WORKDIR ${LAMBDA_TASK_ROOT}
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir '.[aws-lambda]'
CMD ["src.lifesci.aws_lambda.handler"]
